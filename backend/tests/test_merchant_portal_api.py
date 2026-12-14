import uuid
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete
from sqlalchemy.orm import Session

from app.database import get_engine
from app.init_db import initialize_database
from app.main import app
from app.models import (
    Customer,
    CustomerSession,
    Merchant,
    MerchantSession,
    Order,
    OrderItem,
    PaymentAttempt,
    Product,
)

_PASSWORD = "Merchant-Portal-Password-123"


@pytest.fixture(scope="module", autouse=True)
def migrated_database():
    initialize_database()


@pytest.fixture
def merchant_portal_context():
    client = TestClient(app)
    suffix = uuid.uuid4().hex[:12]
    merchants = []
    for label in ("alpha", "beta"):
        resp = client.post(
            "/auth/register",
            json={
                "name": f"Merchant {label}",
                "email": f"merchant-{label}-{suffix}@example.invalid",
                "password": _PASSWORD,
            },
        )
        assert resp.status_code == 201, resp.text
        merchants.append(resp.json())

    customer_resp = client.post(
        "/customer-auth/register",
        json={
            "name": "Portal Customer",
            "email": f"portal-cust-{suffix}@example.invalid",
            "password": _PASSWORD,
        },
    )
    assert customer_resp.status_code == 201, customer_resp.text
    customer = customer_resp.json()

    yield client, merchants[0], merchants[1], customer

    merchant_ids = [uuid.UUID(m["merchant_id"]) for m in merchants]
    customer_id = uuid.UUID(customer["customer_id"])
    with Session(get_engine()) as db:
        db.execute(delete(Order).where(Order.merchant_id.in_(merchant_ids)))
        db.execute(delete(Product).where(Product.merchant_id.in_(merchant_ids)))
        db.execute(
            delete(MerchantSession).where(
                MerchantSession.merchant_id.in_(merchant_ids)
            )
        )
        db.execute(delete(Merchant).where(Merchant.id.in_(merchant_ids)))
        db.execute(
            delete(CustomerSession).where(
                CustomerSession.customer_id == customer_id
            )
        )
        db.execute(delete(Customer).where(Customer.id == customer_id))
        db.commit()


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def test_merchant_products_are_isolated_and_support_crud(
    merchant_portal_context,
):
    client, alpha, beta, customer = merchant_portal_context

    # Customer token must be rejected on merchant routes
    assert (
        client.get(
            "/merchant/products", headers=_auth(customer["access_token"])
        ).status_code
        == 401
    )

    created = client.post(
        "/products",
        headers=_auth(alpha["access_token"]),
        json={
            "merchant_id": alpha["merchant_id"],
            "name": "Alpha Laptop",
            "description": "Merchant Alpha item",
            "price": "45000.00",
            "category": "Laptops",
            "stock_quantity": 5,
        },
    )
    assert created.status_code == 201, created.text
    alpha_product_id = created.json()["id"]

    beta_created = client.post(
        "/products",
        headers=_auth(beta["access_token"]),
        json={
            "merchant_id": beta["merchant_id"],
            "name": "Beta Mouse",
            "price": "1500.00",
            "category": "Accessories",
            "stock_quantity": 10,
        },
    )
    assert beta_created.status_code == 201, beta_created.text
    beta_product_id = beta_created.json()["id"]

    alpha_list = client.get(
        "/merchant/products", headers=_auth(alpha["access_token"])
    )
    assert alpha_list.status_code == 200
    assert [item["id"] for item in alpha_list.json()] == [alpha_product_id]

    # Beta cannot edit or delete Alpha's product
    assert (
        client.patch(
            f"/products/{alpha_product_id}",
            headers=_auth(beta["access_token"]),
            json={"stock_quantity": 99},
        ).status_code
        == 404
    )
    assert (
        client.delete(
            f"/products/{alpha_product_id}",
            headers=_auth(beta["access_token"]),
        ).status_code
        == 404
    )

    # Alpha updates own product stock/price, then deletes Beta's? No, deletes own
    updated = client.patch(
        f"/products/{alpha_product_id}",
        headers=_auth(alpha["access_token"]),
        json={"price": "42000.00", "stock_quantity": 8},
    )
    assert updated.status_code == 200
    assert updated.json()["price"] == "42000.00"
    assert updated.json()["stock_quantity"] == 8

    deleted = client.delete(
        f"/products/{alpha_product_id}", headers=_auth(alpha["access_token"])
    )
    assert deleted.status_code == 204
    assert [
        item["id"]
        for item in client.get(
            "/merchant/products", headers=_auth(beta["access_token"])
        ).json()
    ] == [beta_product_id]


def test_merchant_analytics_excludes_unpaid_cancelled_and_demo_from_real_revenue(
    merchant_portal_context,
):
    client, alpha, beta, customer = merchant_portal_context
    alpha_id = uuid.UUID(alpha["merchant_id"])
    beta_id = uuid.UUID(beta["merchant_id"])
    customer_id = uuid.UUID(customer["customer_id"])

    with Session(get_engine()) as db:
        p1 = Product(
            merchant_id=alpha_id,
            sku=f"sku-a1-{uuid.uuid4().hex[:8]}",
            name="Analytics Item",
            price=Decimal("1000.00"),
            category="Test",
            stock_quantity=20,
        )
        p_beta = Product(
            merchant_id=beta_id,
            sku=f"sku-b1-{uuid.uuid4().hex[:8]}",
            name="Beta Item",
            price=Decimal("5000.00"),
            category="Test",
            stock_quantity=5,
        )
        db.add_all([p1, p_beta])
        db.flush()

        # 1. Real verified Razorpay paid & delivered order (1000.00) -> counts in eligible_paid_revenue & completed_orders
        real_order = Order(
            order_number=f"SP-REAL-{uuid.uuid4().hex[:8].upper()}",
            customer_id=customer_id,
            merchant_id=alpha_id,
            status="delivered",
            payment_status="paid",
            currency="INR",
            subtotal=Decimal("1000.00"),
            total=Decimal("1000.00"),
            items=[
                OrderItem(
                    product_id=p1.id,
                    product_name=p1.name,
                    quantity=1,
                    unit_price=Decimal("1000.00"),
                )
            ],
        )
        # 2. Simulated DEMO paid order (2000.00) -> counts ONLY in demo_paid_orders / demo_revenue
        demo_order = Order(
            order_number=f"SP-DEMO-{uuid.uuid4().hex[:8].upper()}",
            customer_id=customer_id,
            merchant_id=alpha_id,
            status="processing",
            payment_status="paid",
            currency="INR",
            subtotal=Decimal("2000.00"),
            total=Decimal("2000.00"),
            items=[
                OrderItem(
                    product_id=p1.id,
                    product_name=p1.name,
                    quantity=2,
                    unit_price=Decimal("1000.00"),
                )
            ],
        )
        # 3. Unpaid pending order (1000.00) -> counts in pending_orders, NOT revenue
        pending_order = Order(
            order_number=f"SP-PEND-{uuid.uuid4().hex[:8].upper()}",
            customer_id=customer_id,
            merchant_id=alpha_id,
            status="pending",
            payment_status="unpaid",
            currency="INR",
            subtotal=Decimal("1000.00"),
            total=Decimal("1000.00"),
        )
        # 4. Cancelled paid order (1000.00) -> excluded from revenue
        cancelled_order = Order(
            order_number=f"SP-CANC-{uuid.uuid4().hex[:8].upper()}",
            customer_id=customer_id,
            merchant_id=alpha_id,
            status="cancelled",
            payment_status="paid",
            currency="INR",
            subtotal=Decimal("1000.00"),
            total=Decimal("1000.00"),
        )
        # 5. Beta's paid order (5000.00) -> isolated from Alpha
        beta_order = Order(
            order_number=f"SP-BETA-{uuid.uuid4().hex[:8].upper()}",
            customer_id=customer_id,
            merchant_id=beta_id,
            status="delivered",
            payment_status="paid",
            currency="INR",
            subtotal=Decimal("5000.00"),
            total=Decimal("5000.00"),
        )
        db.add_all(
            [real_order, demo_order, pending_order, cancelled_order, beta_order]
        )
        db.flush()

        db.add_all(
            [
                PaymentAttempt(
                    order_id=real_order.id,
                    attempt_number=1,
                    idempotency_key="real-key-1",
                    razorpay_order_id="order_real_1",
                    razorpay_payment_id="pay_real_1",
                    amount_paise=100000,
                    currency="INR",
                    status="paid",
                ),
                PaymentAttempt(
                    order_id=demo_order.id,
                    attempt_number=1,
                    idempotency_key="demo-key-1",
                    razorpay_order_id=None,
                    razorpay_payment_id=None,
                    amount_paise=200000,
                    currency="INR",
                    status="paid",
                ),
                PaymentAttempt(
                    order_id=cancelled_order.id,
                    attempt_number=1,
                    idempotency_key="canc-key-1",
                    razorpay_order_id="order_canc_1",
                    razorpay_payment_id="pay_canc_1",
                    amount_paise=100000,
                    currency="INR",
                    status="paid",
                ),
                PaymentAttempt(
                    order_id=beta_order.id,
                    attempt_number=1,
                    idempotency_key="beta-key-1",
                    razorpay_order_id="order_beta_1",
                    razorpay_payment_id="pay_beta_1",
                    amount_paise=500000,
                    currency="INR",
                    status="paid",
                ),
            ]
        )
        db.commit()

    resp = client.get("/merchant/analytics", headers=_auth(alpha["access_token"]))
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["total_products"] == 1
    assert data["total_orders"] == 4
    assert data["pending_orders"] == 1
    assert data["completed_orders"] == 1
    assert Decimal(data["eligible_paid_revenue"]) == Decimal("1000.00")
    assert data["demo_paid_orders"] == 1
    assert Decimal(data["demo_revenue"]) == Decimal("2000.00")
