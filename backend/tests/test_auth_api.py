import uuid
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, update
from sqlalchemy.orm import Session

from app.auth_admin import set_merchant_password
from app.database import get_engine
from app.init_db import initialize_database
from app.main import app
from app.models import Merchant, MerchantSession, Product
from app.security import hash_access_token

_PASSWORD = "Strong-Example-Password-123"


@pytest.fixture(scope="module", autouse=True)
def migrated_database():
    initialize_database()


@pytest.fixture
def registered_merchants():
    client = TestClient(app)
    token = uuid.uuid4().hex[:12]
    accounts = []
    for suffix in ("one", "two"):
        response = client.post(
            "/auth/register",
            json={
                "name": f"Tenant {suffix} {token}",
                "email": f"tenant-{suffix}-{token}@example.invalid",
                "password": _PASSWORD,
            },
        )
        assert response.status_code == 201, response.text
        accounts.append(response.json())

    yield client, accounts

    merchant_ids = [account["merchant_id"] for account in accounts]
    with Session(get_engine()) as db:
        db.execute(delete(Product).where(Product.merchant_id.in_(merchant_ids)))
        db.execute(
            delete(MerchantSession).where(
                MerchantSession.merchant_id.in_(merchant_ids)
            )
        )
        db.execute(delete(Merchant).where(Merchant.id.in_(merchant_ids)))
        db.commit()


def _product_payload(merchant_id: str) -> dict[str, object]:
    token = uuid.uuid4().hex[:10]
    return {
        "merchant_id": merchant_id,
        "name": f"Private test product {token}",
        "description": "Owned by one merchant",
        "price": "125.00",
        "category": "Test",
        "stock_quantity": 2,
    }


def test_registration_login_and_duplicate_account(registered_merchants):
    client, accounts = registered_merchants
    account = accounts[0]
    with Session(get_engine()) as db:
        merchant = db.get(Merchant, account["merchant_id"])
        assert merchant is not None
        assert merchant.password_hash is not None
        assert _PASSWORD not in merchant.password_hash
        email = merchant.email

    login = client.post("/auth/login", json={"email": email, "password": _PASSWORD})
    assert login.status_code == 200, login.text
    assert login.json()["merchant_id"] == account["merchant_id"]
    assert login.json()["token_type"] == "bearer"

    incorrect_password = client.post(
        "/auth/login", json={"email": email, "password": "Incorrect-password"}
    )
    assert incorrect_password.status_code == 401

    duplicate = client.post(
        "/auth/register",
        json={"name": "Duplicate", "email": email.upper(), "password": _PASSWORD},
    )
    assert duplicate.status_code == 409


def test_login_logout_and_session_expiration(registered_merchants):
    client, accounts = registered_merchants
    account = accounts[0]

    with Session(get_engine()) as db:
        merchant = db.get(Merchant, account["merchant_id"])
        assert merchant is not None
        email = merchant.email

    login = client.post(
        "/auth/login", json={"email": email.upper(), "password": _PASSWORD}
    )
    assert login.status_code == 200, login.text
    access_token = login.json()["access_token"]
    headers = {"Authorization": f"Bearer {access_token}"}

    expired_token = client.post(
        "/auth/login", json={"email": email, "password": _PASSWORD}
    ).json()["access_token"]
    with Session(get_engine()) as db:
        db.execute(
            update(MerchantSession)
            .where(
                MerchantSession.token_hash == hash_access_token(expired_token)
            )
            .values(expires_at=datetime.now(timezone.utc) - timedelta(seconds=1))
        )
        db.commit()
    expired_write = client.post(
        "/products",
        json=_product_payload(account["merchant_id"]),
        headers={"Authorization": f"Bearer {expired_token}"},
    )
    assert expired_write.status_code == 401

    logout = client.post("/auth/logout", headers=headers)
    assert logout.status_code == 204
    revoked_write = client.post(
        "/products",
        json=_product_payload(account["merchant_id"]),
        headers=headers,
    )
    assert revoked_write.status_code == 401


def test_product_writes_are_scoped_to_authenticated_merchant(registered_merchants):
    client, accounts = registered_merchants
    first, second = accounts
    first_headers = {"Authorization": f"Bearer {first['access_token']}"}
    second_headers = {"Authorization": f"Bearer {second['access_token']}"}

    unauthenticated = client.post(
        "/products", json=_product_payload(first["merchant_id"])
    )
    assert unauthenticated.status_code == 401

    created = client.post(
        "/products",
        json=_product_payload(first["merchant_id"]),
        headers=first_headers,
    )
    assert created.status_code == 201, created.text
    product_id = created.json()["id"]

    cross_tenant_create = client.post(
        "/products",
        json=_product_payload(second["merchant_id"]),
        headers=first_headers,
    )
    assert cross_tenant_create.status_code == 403
    assert client.get(f"/products/{product_id}").status_code == 200

    cross_tenant_update = client.patch(
        f"/products/{product_id}",
        json={"name": "Unauthorized edit"},
        headers=second_headers,
    )
    cross_tenant_delete = client.delete(
        f"/products/{product_id}", headers=second_headers
    )
    assert cross_tenant_update.status_code == 404
    assert cross_tenant_delete.status_code == 404

    owner_update = client.patch(
        f"/products/{product_id}",
        json={"name": "Owner edit"},
        headers=first_headers,
    )
    assert owner_update.status_code == 200
    assert owner_update.json()["name"] == "Owner edit"
    assert (
        client.delete(f"/products/{product_id}", headers=first_headers).status_code
        == 204
    )


def test_legacy_merchant_can_be_activated_without_a_public_password_reset():
    token = uuid.uuid4().hex[:12]
    email = f"legacy-{token}@example.invalid"
    with Session(get_engine()) as db:
        merchant = Merchant(name="Legacy merchant", email=email)
        db.add(merchant)
        db.commit()
        merchant_id = merchant.id

    try:
        set_merchant_password(email, _PASSWORD)
        login = TestClient(app).post(
            "/auth/login", json={"email": email, "password": _PASSWORD}
        )
        assert login.status_code == 200, login.text
    finally:
        with Session(get_engine()) as db:
            db.execute(
                delete(MerchantSession).where(
                    MerchantSession.merchant_id == merchant_id
                )
            )
            db.execute(delete(Merchant).where(Merchant.id == merchant_id))
            db.commit()
