import uuid
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete
from sqlalchemy.orm import Session

from app.auth_admin import set_customer_password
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
    Product,
)

_PASSWORD = "Customer-Example-Password-123"


@pytest.fixture(scope="module", autouse=True)
def migrated_database():
    initialize_database()


@pytest.fixture
def commerce_accounts():
    client = TestClient(app)
    suffix = uuid.uuid4().hex[:12]
    customers = []
    merchants = []
    for role, name in (("customer", "Customer"), ("other-customer", "Other")):
        response = client.post(
            "/customer-auth/register",
            json={
                "name": name,
                "email": f"{role}-{suffix}@example.invalid",
                "password": _PASSWORD,
            },
        )
        assert response.status_code == 201, response.text
        customers.append(response.json())

    for role in ("seller", "other-seller"):
        response = client.post(
            "/auth/register",
            json={
                "name": role,
                "email": f"{role}-{suffix}@example.invalid",
                "password": _PASSWORD,
            },
        )
        assert response.status_code == 201, response.text
        merchants.append(response.json())

    with Session(get_engine()) as db:
        first_product = Product(
            merchant_id=merchants[0]["merchant_id"],
            sku=f"cart-first-{suffix}",
            name="Cart test product",
            description="A product whose price and stock can change",
            price=Decimal("25.00"),
            category="Test",
            stock_quantity=10,
        )
        zero_stock_product = Product(
            merchant_id=merchants[0]["merchant_id"],
            sku=f"cart-zero-{suffix}",
            name="Unavailable product",
            price=Decimal("9.00"),
            category="Test",
            stock_quantity=0,
        )
        other_seller_product = Product(
            merchant_id=merchants[1]["merchant_id"],
            sku=f"cart-other-{suffix}",
            name="Different seller product",
            price=Decimal("15.00"),
            category="Test",
            stock_quantity=5,
        )
        db.add_all([first_product, zero_stock_product, other_seller_product])
        db.commit()
        products = {
            "first": str(first_product.id),
            "zero_stock": str(zero_stock_product.id),
            "other_seller": str(other_seller_product.id),
        }

    yield client, customers, merchants, products

    customer_ids = [account["customer_id"] for account in customers]
    merchant_ids = [account["merchant_id"] for account in merchants]
    with Session(get_engine()) as db:
        db.execute(delete(Order).where(Order.customer_id.in_(customer_ids)))
        db.execute(delete(CartItem).where(CartItem.customer_id.in_(customer_ids)))
        db.execute(delete(CustomerSession).where(CustomerSession.customer_id.in_(customer_ids)))
        db.execute(delete(Customer).where(Customer.id.in_(customer_ids)))
        db.execute(delete(Product).where(Product.merchant_id.in_(merchant_ids)))
        db.execute(
            delete(MerchantSession).where(
                MerchantSession.merchant_id.in_(merchant_ids)
            )
        )
        db.execute(delete(Merchant).where(Merchant.id.in_(merchant_ids)))
        db.commit()


def _customer_headers(account: dict[str, str]) -> dict[str, str]:
    return {"Authorization": f"Bearer {account['access_token']}"}


def _merchant_headers(account: dict[str, str]) -> dict[str, str]:
    return {"Authorization": f"Bearer {account['access_token']}"}


def _add_item(
    client: TestClient,
    headers: dict[str, str],
    product_id: str,
    quantity: int = 1,
):
    return client.post(
        "/cart/items",
        json={"product_id": product_id, "quantity": quantity},
        headers=headers,
    )


def _create_order(
    client: TestClient, headers: dict[str, str], idempotency_key: str
):
    return client.post(
        "/orders",
        headers={**headers, "Idempotency-Key": idempotency_key},
    )


def test_customer_auth_and_cart_use_current_database_product_values(commerce_accounts):
    client, customers, _, products = commerce_accounts
    headers = _customer_headers(customers[0])

    assert client.get("/cart").status_code == 401
    empty = client.get("/cart", headers=headers)
    assert empty.status_code == 200
    assert empty.json()["items"] == []

    added = client.post(
        "/cart/items",
        json={
            "product_id": products["first"],
            "quantity": 2,
            "price": "0.01",
        },
        headers=headers,
    )
    assert added.status_code == 201, added.text
    assert added.json()["items"][0]["unit_price"] == "25.00"
    assert added.json()["items"][0]["subtotal"] == "50.00"

    with Session(get_engine()) as db:
        product = db.get(Product, uuid.UUID(products["first"]))
        assert product is not None
        product.price = Decimal("31.25")
        db.commit()

    current_cart = client.get("/cart", headers=headers)
    assert current_cart.json()["items"][0]["unit_price"] == "31.25"
    assert current_cart.json()["subtotal"] == "62.50"

    too_many = client.patch(
        f"/cart/items/{products['first']}",
        json={"quantity": 11},
        headers=headers,
    )
    assert too_many.status_code == 409
    invalid_quantity = client.patch(
        f"/cart/items/{products['first']}",
        json={"quantity": 0},
        headers=headers,
    )
    assert invalid_quantity.status_code == 422

    updated = client.patch(
        f"/cart/items/{products['first']}",
        json={"quantity": 3},
        headers=headers,
    )
    assert updated.status_code == 200
    assert updated.json()["subtotal"] == "93.75"

    removed = client.delete(
        f"/cart/items/{products['first']}", headers=headers
    )
    assert removed.status_code == 204
    assert client.get("/cart", headers=headers).json()["items"] == []


def test_cart_rejects_unavailable_products_and_second_merchant(commerce_accounts):
    client, customers, _, products = commerce_accounts
    headers = _customer_headers(customers[0])

    unavailable = _add_item(client, headers, products["zero_stock"])
    assert unavailable.status_code == 409

    first = _add_item(client, headers, products["first"])
    assert first.status_code == 201
    other_seller = _add_item(client, headers, products["other_seller"])
    assert other_seller.status_code == 409
    assert len(client.get("/cart", headers=headers).json()["items"]) == 1


def test_order_uses_locked_current_price_reserves_stock_and_is_idempotent(
    commerce_accounts,
):
    client, customers, _, products = commerce_accounts
    headers = _customer_headers(customers[0])
    assert _add_item(client, headers, products["first"], quantity=2).status_code == 201

    with Session(get_engine()) as db:
        product = db.get(Product, uuid.UUID(products["first"]))
        assert product is not None
        product.price = Decimal("29.99")
        db.commit()

    order_response = _create_order(client, headers, "cart-order-test-001")
    assert order_response.status_code == 201, order_response.text
    order = order_response.json()
    assert order["status"] == "pending"
    assert order["subtotal"] == "59.98"
    assert order["total"] == "59.98"
    assert order["items"][0]["product_name"] == "Cart test product"
    assert order["items"][0]["unit_price"] == "29.99"
    order_id = order["id"]

    replay = _create_order(client, headers, "cart-order-test-001")
    assert replay.status_code == 201
    assert replay.json()["id"] == order_id
    with Session(get_engine()) as db:
        product = db.get(Product, uuid.UUID(products["first"]))
        persisted_order = db.get(Order, uuid.UUID(order_id))
        assert product is not None
        assert product.stock_quantity == 8
        assert persisted_order is not None
        assert len(persisted_order.items) == 1
    assert client.get("/cart", headers=headers).json()["items"] == []


def test_order_creation_rejects_stale_stock_without_clearing_cart(commerce_accounts):
    client, customers, _, products = commerce_accounts
    headers = _customer_headers(customers[0])
    assert _add_item(client, headers, products["first"]).status_code == 201

    with Session(get_engine()) as db:
        product = db.get(Product, uuid.UUID(products["first"]))
        assert product is not None
        product.stock_quantity = 0
        db.commit()

    response = _create_order(client, headers, "stale-stock-test-01")
    assert response.status_code == 409
    assert client.get("/cart", headers=headers).json()["items"][0]["quantity"] == 1
    assert client.get("/orders", headers=headers).json() == []


def test_order_transaction_rolls_back_prior_stock_changes_on_late_failure(
    commerce_accounts,
):
    client, customers, _, products = commerce_accounts
    headers = _customer_headers(customers[0])

    with Session(get_engine()) as db:
        unavailable = db.get(Product, uuid.UUID(products["zero_stock"]))
        assert unavailable is not None
        unavailable.stock_quantity = 5
        db.commit()
    assert _add_item(client, headers, products["first"], quantity=2).status_code == 201
    assert _add_item(client, headers, products["zero_stock"]).status_code == 201

    with Session(get_engine()) as db:
        unavailable = db.get(Product, uuid.UUID(products["zero_stock"]))
        assert unavailable is not None
        unavailable.stock_quantity = 0
        db.commit()

    response = _create_order(client, headers, "rollback-order-test-01")
    assert response.status_code == 409
    assert len(client.get("/cart", headers=headers).json()["items"]) == 2
    assert client.get("/orders", headers=headers).json() == []
    with Session(get_engine()) as db:
        first = db.get(Product, uuid.UUID(products["first"]))
        unavailable = db.get(Product, uuid.UUID(products["zero_stock"]))
        assert first is not None
        assert unavailable is not None
        assert first.stock_quantity == 10
        assert unavailable.stock_quantity == 0


def test_customers_cannot_read_each_others_orders_and_can_cancel_pending(
    commerce_accounts,
):
    client, customers, _, products = commerce_accounts
    owner_headers = _customer_headers(customers[0])
    other_headers = _customer_headers(customers[1])
    assert _add_item(client, owner_headers, products["first"], quantity=2).status_code == 201
    order_response = _create_order(client, owner_headers, "privacy-order-test-01")
    assert order_response.status_code == 201
    order = order_response.json()
    order_id = order["id"]

    assert client.get(f"/orders/{order_id}").status_code == 401
    assert client.get(f"/orders/{order_id}", headers=other_headers).status_code == 404
    assert client.get("/orders", headers=other_headers).json() == []
    assert client.get(f"/orders/{order_id}", headers=owner_headers).status_code == 200

    with Session(get_engine()) as db:
        product = db.get(Product, uuid.UUID(products["first"]))
        assert product is not None
        assert product.stock_quantity == 8

    cancelled = client.post(
        f"/orders/{order_id}/cancel", headers=owner_headers
    )
    assert cancelled.status_code == 200
    assert cancelled.json()["status"] == "cancelled"
    assert (
        client.post(f"/orders/{order_id}/cancel", headers=owner_headers).json()[
            "status"
        ]
        == "cancelled"
    )
    with Session(get_engine()) as db:
        product = db.get(Product, uuid.UUID(products["first"]))
        assert product is not None
        assert product.stock_quantity == 10


def test_merchant_order_status_lifecycle_and_tenant_scope(commerce_accounts):
    client, customers, merchants, products = commerce_accounts
    customer_headers = _customer_headers(customers[0])
    owner_headers = _merchant_headers(merchants[0])
    other_merchant_headers = _merchant_headers(merchants[1])
    assert _add_item(client, customer_headers, products["first"]).status_code == 201
    order = _create_order(client, customer_headers, "status-order-test-01").json()
    order_id = order["id"]
    with Session(get_engine()) as db:
        persisted_order = db.get(Order, uuid.UUID(order_id))
        assert persisted_order is not None
        persisted_order.payment_status = "paid"
        db.commit()

    assert len(client.get("/merchant/orders", headers=owner_headers).json()) == 1
    assert client.get("/merchant/orders", headers=other_merchant_headers).json() == []
    assert (
        client.patch(
            f"/merchant/orders/{order_id}/status",
            json={"status": "processing"},
            headers=other_merchant_headers,
        ).status_code
        == 404
    )

    for order_status in ("processing", "shipped", "delivered"):
        response = client.patch(
            f"/merchant/orders/{order_id}/status",
            json={"status": order_status},
            headers=owner_headers,
        )
        assert response.status_code == 200, response.text
        assert response.json()["status"] == order_status

    invalid_transition = client.patch(
        f"/merchant/orders/{order_id}/status",
        json={"status": "processing"},
        headers=owner_headers,
    )
    assert invalid_transition.status_code == 409


def test_customer_login_logout_and_legacy_activation(commerce_accounts):
    client, customers, _, _ = commerce_accounts
    with Session(get_engine()) as db:
        customer = db.get(Customer, customers[0]["customer_id"])
        assert customer is not None
        email = customer.email
        assert customer.password_hash is not None
        assert _PASSWORD not in customer.password_hash

    login = client.post(
        "/customer-auth/login",
        json={"email": email.upper(), "password": _PASSWORD},
    )
    assert login.status_code == 200, login.text
    token_headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
    assert (
        client.post("/customer-auth/logout", headers=token_headers).status_code
        == 204
    )
    assert client.get("/cart", headers=token_headers).status_code == 401

    duplicate = client.post(
        "/customer-auth/register",
        json={"name": "Duplicate", "email": email, "password": _PASSWORD},
    )
    assert duplicate.status_code == 409
    incorrect_password = client.post(
        "/customer-auth/login",
        json={"email": email, "password": "Wrong-Customer-Password"},
    )
    assert incorrect_password.status_code == 401

    suffix = uuid.uuid4().hex[:12]
    legacy_email = f"legacy-customer-{suffix}@example.invalid"
    with Session(get_engine()) as db:
        legacy_customer = Customer(name="Legacy Customer", email=legacy_email)
        db.add(legacy_customer)
        db.commit()
        legacy_customer_id = legacy_customer.id
    try:
        set_customer_password(legacy_email, _PASSWORD)
        activated = client.post(
            "/customer-auth/login",
            json={"email": legacy_email, "password": _PASSWORD},
        )
        assert activated.status_code == 200, activated.text
    finally:
        with Session(get_engine()) as db:
            db.execute(
                delete(CustomerSession).where(
                    CustomerSession.customer_id == legacy_customer_id
                )
            )
            db.execute(
                delete(Customer).where(Customer.id == legacy_customer_id)
            )
            db.commit()
