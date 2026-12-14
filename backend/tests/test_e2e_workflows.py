import json
import uuid
from decimal import Decimal
from unittest.mock import Mock

import pytest
import requests
from fastapi.testclient import TestClient
from sqlalchemy import delete
from sqlalchemy.orm import Session

from app.database import get_engine
from app.init_db import initialize_database
from app.main import app
from app.models import (
    CartItem,
    Customer,
    CustomerSession,
    Merchant,
    MerchantSession,
    Order,
    OrderItem,
    PaymentAttempt,
    PaymentCapture,
    PaymentRecoveryEvent,
    PaymentWebhookEvent,
    Product,
)
from app.routers.payments import _get_client
from app.services import gemini as gemini_module
from app.services.razorpay import RazorpayClient

_PASSWORD = "Workflow-Test-Password-123"


@pytest.fixture(scope="module", autouse=True)
def migrated_database():
    initialize_database()


@pytest.fixture
def workflow_cleanup():
    merchant_ids: list[uuid.UUID] = []
    customer_ids: list[uuid.UUID] = []
    yield merchant_ids, customer_ids

    with Session(get_engine()) as db:
        if customer_ids:
            order_ids = [
                row[0]
                for row in db.query(Order.id)
                .filter(Order.customer_id.in_(customer_ids))
                .all()
            ]
            if order_ids:
                attempt_ids = [
                    row[0]
                    for row in db.query(PaymentAttempt.id)
                    .filter(PaymentAttempt.order_id.in_(order_ids))
                    .all()
                ]
                if attempt_ids:
                    db.execute(
                        delete(PaymentCapture).where(
                            PaymentCapture.payment_attempt_id.in_(attempt_ids)
                        )
                    )
                    db.execute(
                        delete(PaymentRecoveryEvent).where(
                            PaymentRecoveryEvent.payment_attempt_id.in_(attempt_ids)
                        )
                    )
                db.execute(
                    delete(PaymentAttempt).where(PaymentAttempt.order_id.in_(order_ids))
                )
                db.execute(delete(OrderItem).where(OrderItem.order_id.in_(order_ids)))
                db.execute(delete(Order).where(Order.id.in_(order_ids)))
            db.execute(delete(CartItem).where(CartItem.customer_id.in_(customer_ids)))
            db.execute(
                delete(CustomerSession).where(
                    CustomerSession.customer_id.in_(customer_ids)
                )
            )
            db.execute(delete(Customer).where(Customer.id.in_(customer_ids)))
        if merchant_ids:
            db.execute(delete(Product).where(Product.merchant_id.in_(merchant_ids)))
            db.execute(
                delete(MerchantSession).where(
                    MerchantSession.merchant_id.in_(merchant_ids)
                )
            )
            db.execute(delete(Merchant).where(Merchant.id.in_(merchant_ids)))
        db.commit()


def test_complete_customer_merchant_payment_and_ai_workflows(
    workflow_cleanup, monkeypatch: pytest.MonkeyPatch
):
    merchant_ids, customer_ids = workflow_cleanup
    client = TestClient(app)
    suffix = uuid.uuid4().hex[:10]

    # ------------------------------------------------------------------
    # MERCHANT: Register, login, add/edit/delete products with specs
    # ------------------------------------------------------------------
    m_reg = client.post(
        "/auth/register",
        json={
            "name": "E2E Merchant",
            "email": f"e2e-merch-{suffix}@example.invalid",
            "password": _PASSWORD,
        },
    )
    assert m_reg.status_code == 201, m_reg.text
    merchant_id = m_reg.json()["merchant_id"]
    merchant_ids.append(uuid.UUID(merchant_id))

    m_login = client.post(
        "/auth/login",
        json={
            "email": f"e2e-merch-{suffix}@example.invalid",
            "password": _PASSWORD,
        },
    )
    assert m_login.status_code == 200
    m_headers = {"Authorization": f"Bearer {m_login.json()['access_token']}"}

    # Add Laptop A + Laptop B + Disposable Product C
    prod_a = client.post(
        "/products",
        json={
            "merchant_id": merchant_id,
            "name": f"ZenBook E2E {suffix}",
            "category": "Laptop",
            "price": "65000.00",
            "stock_quantity": 4,
            "description": "Lightweight laptop with long battery life",
            "specifications": {"Processor": "Core Ultra 5", "RAM": "16 GB"},
        },
        headers=m_headers,
    )
    assert prod_a.status_code == 201, prod_a.text
    prod_a_id = prod_a.json()["id"]

    prod_b = client.post(
        "/products",
        json={
            "merchant_id": merchant_id,
            "name": f"IdeaPad E2E {suffix}",
            "category": "Laptop",
            "price": "48000.00",
            "stock_quantity": 3,
            "description": "Budget coding laptop",
            "specifications": {"Processor": "Ryzen 5"},
        },
        headers=m_headers,
    )
    assert prod_b.status_code == 201, prod_b.text
    prod_b_id = prod_b.json()["id"]

    prod_c = client.post(
        "/products",
        json={
            "merchant_id": merchant_id,
            "name": f"TempMouse {suffix}",
            "category": "Accessories",
            "price": "999.00",
            "stock_quantity": 10,
        },
        headers=m_headers,
    )
    assert prod_c.status_code == 201
    prod_c_id = prod_c.json()["id"]

    # Edit product + specs, then delete TempMouse
    edit_resp = client.patch(
        f"/products/{prod_a_id}",
        json={
            "price": "64000.00",
            "specifications": {
                "Processor": "Core Ultra 5",
                "RAM": "16 GB",
                "Battery": "65 Wh",
            },
        },
        headers=m_headers,
    )
    assert edit_resp.status_code == 200
    assert edit_resp.json()["specifications"]["Battery"] == "65 Wh"
    assert client.delete(f"/products/{prod_c_id}", headers=m_headers).status_code == 204

    # Merchant isolation check: second merchant cannot edit/delete first merchant's product
    m2_reg = client.post(
        "/auth/register",
        json={
            "name": "Other Merchant",
            "email": f"e2e-other-{suffix}@example.invalid",
            "password": _PASSWORD,
        },
    )
    assert m2_reg.status_code == 201
    merchant_ids.append(uuid.UUID(m2_reg.json()["merchant_id"]))
    m2_headers = {"Authorization": f"Bearer {m2_reg.json()['access_token']}"}
    assert (
        client.patch(
            f"/products/{prod_a_id}",
            json={"price": "1.00"},
            headers=m2_headers,
        ).status_code
        == 404
    )

    # ------------------------------------------------------------------
    # CUSTOMER + AI: Register, login, search, chat, compare
    # ------------------------------------------------------------------
    c_reg = client.post(
        "/customer-auth/register",
        json={
            "name": "E2E Customer",
            "email": f"e2e-cust-{suffix}@example.invalid",
            "password": _PASSWORD,
        },
    )
    assert c_reg.status_code == 201, c_reg.text
    customer_ids.append(uuid.UUID(c_reg.json()["customer_id"]))

    c_login = client.post(
        "/customer-auth/login",
        json={
            "email": f"e2e-cust-{suffix}@example.invalid",
            "password": _PASSWORD,
        },
    )
    assert c_login.status_code == 200
    c_headers = {"Authorization": f"Bearer {c_login.json()['access_token']}"}

    search_resp = client.get("/products", params={"q": suffix})
    assert search_resp.status_code == 200
    assert {item["id"] for item in search_resp.json()} == {prod_a_id, prod_b_id}

    # AI chat with mocked Gemini HTTP success
    monkeypatch.setenv("GEMINI_API_KEY", "mock-gemini-key")
    gemini_chat_ok = Mock()
    gemini_chat_ok.raise_for_status = Mock()
    gemini_chat_ok.json.return_value = {
        "candidates": [
            {
                "content": {
                    "parts": [
                        {
                            "text": json.dumps(
                                {
                                    "category": "Laptop",
                                    "min_budget": None,
                                    "max_budget": 70000,
                                    "keywords": [suffix],
                                    "preferences": ["long battery life"],
                                }
                            )
                        }
                    ]
                }
            }
        ]
    }
    monkeypatch.setattr(gemini_module.requests, "post", Mock(return_value=gemini_chat_ok))
    chat_resp = client.post(
        "/shopping/chat",
        json={"query": f"laptop {suffix} under 70000 with long battery life"},
    )
    assert chat_resp.status_code == 200
    assert chat_resp.json()["status"] == "success"
    top_ids = {r["product_id"] for r in chat_resp.json()["recommendations"][:2]}
    assert top_ids == {prod_a_id, prod_b_id}

    # AI comparison with timeout fallback -> deterministic & no invented specs
    monkeypatch.setattr(
        gemini_module.requests,
        "post",
        Mock(side_effect=requests.Timeout("timeout")),
    )
    cmp_resp = client.post(
        "/shopping/compare", json={"product_ids": [prod_a_id, prod_b_id]}
    )
    assert cmp_resp.status_code == 200
    cmp_data = cmp_resp.json()
    assert cmp_data["source"] == "deterministic"
    assert cmp_data["products"][1]["specifications"]["RAM"] == "Not available"
    assert cmp_data["products"][1]["specifications"]["Battery"] == "Not available"

    # ------------------------------------------------------------------
    # CART + STOCK VALIDATION + ORDER + DEMO CHECKOUT + IDEMPOTENCY
    # ------------------------------------------------------------------
    # Exceeding stock fails with 409
    assert (
        client.post(
            "/cart/items",
            json={"product_id": prod_b_id, "quantity": 99},
            headers=c_headers,
        ).status_code
        == 409
    )
    assert (
        client.post(
            "/cart/items",
            json={"product_id": prod_b_id, "quantity": 2},
            headers=c_headers,
        ).status_code
        == 201
    )
    # Remove then re-add 1 unit of prod_a
    assert (
        client.delete(f"/cart/items/{prod_b_id}", headers=c_headers).status_code
        == 204
    )
    assert (
        client.post(
            "/cart/items",
            json={"product_id": prod_a_id, "quantity": 1},
            headers=c_headers,
        ).status_code
        == 201
    )

    order_resp = client.post(
        "/orders",
        headers={**c_headers, "Idempotency-Key": f"e2e-order-1-{suffix}"},
    )
    assert order_resp.status_code == 201, order_resp.text
    order_1_id = order_resp.json()["id"]

    # Demo payment + idempotency
    demo_1 = client.post(
        f"/orders/{order_1_id}/demo-payment",
        json={"payment_method": "upi"},
        headers={**c_headers, "Idempotency-Key": f"e2e-demo-{suffix}"},
    )
    assert demo_1.status_code == 200, demo_1.text
    assert demo_1.json()["is_demo"] is True
    assert demo_1.json()["payment_status"] == "paid"

    demo_2 = client.post(
        f"/orders/{order_1_id}/demo-payment",
        json={"payment_method": "card"},
        headers={**c_headers, "Idempotency-Key": f"e2e-demo-{suffix}"},
    )
    assert demo_2.status_code == 200
    assert demo_2.json()["transaction_reference"] == demo_1.json()["transaction_reference"]

    # Order history & merchant analytics (DEMO revenue isolated from real Razorpay revenue)
    history = client.get("/orders", headers=c_headers)
    assert history.status_code == 200
    assert any(o["id"] == order_1_id and o["payment_status"] == "paid" for o in history.json())

    analytics = client.get("/merchant/analytics", headers=m_headers).json()
    assert analytics["total_products"] == 2
    assert analytics["demo_paid_orders"] == 1
    assert Decimal(analytics["demo_revenue"]) == Decimal("64000.00")
    assert Decimal(analytics["eligible_paid_revenue"]) == Decimal("0.00")

    # Merchant updates order status processing -> shipped -> delivered
    assert (
        client.patch(
            f"/merchant/orders/{order_1_id}/status",
            json={"status": "shipped"},
            headers=m_headers,
        ).status_code
        == 200
    )
    assert (
        client.patch(
            f"/merchant/orders/{order_1_id}/status",
            json={"status": "delivered"},
            headers=m_headers,
        ).status_code
        == 200
    )

    # ------------------------------------------------------------------
    # SECOND ORDER: Mocked Razorpay failure/recovery + customer cancellation
    # ------------------------------------------------------------------
    assert (
        client.post(
            "/cart/items",
            json={"product_id": prod_b_id, "quantity": 1},
            headers=c_headers,
        ).status_code
        == 201
    )
    order_2 = client.post(
        "/orders",
        headers={**c_headers, "Idempotency-Key": f"e2e-order-2-{suffix}"},
    )
    assert order_2.status_code == 201
    order_2_id = order_2.json()["id"]

    monkeypatch.setenv("RAZORPAY_MODE", "test")
    monkeypatch.setenv("RAZORPAY_KEY_ID", "rzp_test_e2e_key")
    monkeypatch.setenv("RAZORPAY_KEY_SECRET", "e2e_secret")
    fake_razorpay = RazorpayClient()
    created_order_meta: dict = {}

    def _mock_create_order(**kwargs):
        created_order_meta["id"] = f"order_rzp_{suffix}"
        created_order_meta["amount"] = kwargs["amount"]
        created_order_meta["currency"] = kwargs["currency"]
        created_order_meta["receipt"] = kwargs["receipt"]
        created_order_meta["notes"] = kwargs["notes"]
        created_order_meta["status"] = "created"
        return dict(created_order_meta)

    monkeypatch.setattr(fake_razorpay, "create_order", _mock_create_order)
    monkeypatch.setattr(
        fake_razorpay,
        "fetch_order",
        lambda rzp_order_id: {**created_order_meta, "status": "attempted"},
    )
    monkeypatch.setattr(
        fake_razorpay,
        "fetch_order_payments",
        lambda rzp_order_id: {
            "items": [
                {
                    "id": f"pay_fail_{suffix}",
                    "order_id": rzp_order_id,
                    "amount": 4800000,
                    "currency": "INR",
                    "status": "failed",
                }
            ]
        },
    )
    app.dependency_overrides[_get_client] = lambda: fake_razorpay
    try:
        attempt_resp = client.post(
            f"/orders/{order_2_id}/payments",
            headers={**c_headers, "Idempotency-Key": f"e2e-pay-2-{suffix}"},
        )
        assert attempt_resp.status_code == 201 or attempt_resp.status_code == 200, attempt_resp.text

        reconcile_resp = client.post(
            f"/orders/{order_2_id}/payments/reconcile", headers=c_headers
        )
        assert reconcile_resp.status_code == 200
        assert reconcile_resp.json()["outcome"] == "failed"

        recovery_resp = client.get(
            f"/orders/{order_2_id}/payment-recovery", headers=c_headers
        )
        assert recovery_resp.status_code == 200
        assert recovery_resp.json()["can_retry"] is True
    finally:
        app.dependency_overrides.pop(_get_client, None)

    cancel_resp = client.post(f"/orders/{order_2_id}/cancel", headers=c_headers)
    assert cancel_resp.status_code == 200
    assert cancel_resp.json()["status"] == "cancelled"

    # Stock for prod_b restored back to 3 after cancellation
    prod_b_after = client.get(f"/products/{prod_b_id}").json()
    assert prod_b_after["stock_quantity"] == 3
