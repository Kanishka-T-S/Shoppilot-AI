import json
import uuid
from unittest.mock import Mock

import pytest
import requests
from fastapi.testclient import TestClient
from sqlalchemy import delete
from sqlalchemy.orm import Session

from app.database import get_engine
from app.init_db import initialize_database
from app.main import app
from app.models import Merchant, MerchantSession, Product
from app.services import gemini as gemini_module

_PASSWORD = "Comparison-Test-Password-123"


@pytest.fixture(scope="module", autouse=True)
def migrated_database():
    initialize_database()


@pytest.fixture
def comparison_context():
    client = TestClient(app)
    suffix = uuid.uuid4().hex[:12]
    merchants = []
    for label in ("alpha", "beta"):
        resp = client.post(
            "/auth/register",
            json={
                "name": f"Compare Merchant {label}",
                "email": f"compare-{label}-{suffix}@example.invalid",
                "password": _PASSWORD,
            },
        )
        assert resp.status_code == 201, resp.text
        merchants.append(resp.json())

    yield client, merchants[0], merchants[1]

    merchant_ids = [uuid.UUID(m["merchant_id"]) for m in merchants]
    with Session(get_engine()) as db:
        db.execute(delete(Product).where(Product.merchant_id.in_(merchant_ids)))
        db.execute(
            delete(MerchantSession).where(
                MerchantSession.merchant_id.in_(merchant_ids)
            )
        )
        db.execute(delete(Merchant).where(Merchant.id.in_(merchant_ids)))
        db.commit()


def _create_product(
    client: TestClient,
    merchant: dict,
    *,
    name: str,
    category: str,
    price: str,
    stock_quantity: int,
    specifications: dict[str, str] | None = None,
) -> dict:
    payload: dict = {
        "merchant_id": merchant["merchant_id"],
        "name": name,
        "category": category,
        "price": price,
        "stock_quantity": stock_quantity,
    }
    if specifications is not None:
        payload["specifications"] = specifications
    resp = client.post(
        "/products",
        json=payload,
        headers={"Authorization": f"Bearer {merchant['access_token']}"},
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


def test_compare_two_three_and_four_products_with_category_specs_and_missing_values(
    comparison_context, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    client, merchant_a, _ = comparison_context

    laptop_1 = _create_product(
        client,
        merchant_a,
        name="AeroBook Pro 14",
        category="Laptop",
        price="79990.00",
        stock_quantity=5,
        specifications={
            "Processor": "Intel Core Ultra 7",
            "RAM": "16 GB",
            "Storage": "512 GB SSD",
            "Warranty": "2 Years Onsite",
        },
    )
    laptop_2 = _create_product(
        client,
        merchant_a,
        name="LiteBook Air 13",
        category="Laptop",
        price="54990.00",
        stock_quantity=0,
        specifications={
            "Processor": "AMD Ryzen 5",
            "RAM": "8 GB",
        },
    )
    phone = _create_product(
        client,
        merchant_a,
        name="NovaPhone 5G",
        category="Mobile",
        price="29999.00",
        stock_quantity=8,
        specifications={"Camera": "50 MP OIS", "Battery": "5000 mAh"},
    )
    desk = _create_product(
        client,
        merchant_a,
        name="Oak Studio Desk",
        category="Furniture",
        price="14999.00",
        stock_quantity=3,
        specifications=None,
    )

    for ids in (
        [laptop_1["id"], laptop_2["id"]],
        [laptop_1["id"], laptop_2["id"], phone["id"]],
        [laptop_1["id"], laptop_2["id"], phone["id"], desk["id"]],
    ):
        resp = client.post("/shopping/compare", json={"product_ids": ids})
        assert resp.status_code == 200, resp.text
        data = resp.json()
        assert data["source"] == "deterministic"
        assert len(data["products"]) == len(ids)
        assert data["summary"]
        assert data["trade_offs"]

        rows_by_label = {row["label"]: row["values"] for row in data["comparison_rows"]}
        assert rows_by_label["RAM"][laptop_1["id"]] == "16 GB"
        assert rows_by_label["RAM"][laptop_2["id"]] == "8 GB"
        assert rows_by_label["Battery"][laptop_1["id"]] == "Not available"
        assert rows_by_label["Graphics"][laptop_2["id"]] == "Not available"
        assert rows_by_label["Warranty"][laptop_1["id"]] == "2 Years Onsite"
        assert rows_by_label["Warranty"][laptop_2["id"]] == "Not available"


def test_compare_validation_rejects_invalid_counts_duplicates_and_missing_products(
    comparison_context,
):
    client, merchant_a, _ = comparison_context
    products = [
        _create_product(
            client,
            merchant_a,
            name=f"Item {idx}",
            category="Electronics",
            price="1000.00",
            stock_quantity=2,
        )
        for idx in range(5)
    ]
    ids = [p["id"] for p in products]

    assert client.post("/shopping/compare", json={"product_ids": [ids[0]]}).status_code == 422
    assert client.post("/shopping/compare", json={"product_ids": ids}).status_code == 422
    assert (
        client.post("/shopping/compare", json={"product_ids": [ids[0], ids[0]]}).status_code
        == 422
    )
    missing_resp = client.post(
        "/shopping/compare", json={"product_ids": [ids[0], str(uuid.uuid4())]}
    )
    assert missing_resp.status_code == 404


def test_compare_uses_gemini_when_available_and_falls_back_on_error_or_invalid_output(
    comparison_context, monkeypatch: pytest.MonkeyPatch
):
    client, merchant_a, _ = comparison_context
    p1 = _create_product(
        client,
        merchant_a,
        name="PixelTab S1",
        category="Mobile",
        price="24999.00",
        stock_quantity=4,
        specifications={"RAM": "8 GB", "Battery": "6000 mAh"},
    )
    p2 = _create_product(
        client,
        merchant_a,
        name="PixelTab Lite",
        category="Mobile",
        price="18999.00",
        stock_quantity=6,
        specifications={"RAM": "6 GB"},
    )

    monkeypatch.setenv("GEMINI_API_KEY", "test-gemini-key")
    monkeypatch.setenv("GEMINI_MODEL", "gemini-3.8-flash")

    ok_response = Mock()
    ok_response.raise_for_status = Mock()
    ok_response.json.return_value = {
        "candidates": [
            {
                "content": {
                    "parts": [
                        {
                            "text": json.dumps(
                                {
                                    "summary": "PixelTab Lite saves ₹6,000, while PixelTab S1 offers 8 GB RAM.",
                                    "trade_offs": [
                                        "PixelTab S1 has 8 GB RAM vs 6 GB on PixelTab Lite.",
                                        "Battery is Not available for PixelTab Lite.",
                                    ],
                                }
                            )
                        }
                    ]
                }
            }
        ]
    }
    post_mock = Mock(return_value=ok_response)
    monkeypatch.setattr(gemini_module.requests, "post", post_mock)

    resp = client.post(
        "/shopping/compare",
        json={"product_ids": [p1["id"], p2["id"]], "focus": "memory"},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["source"] == "gemini"
    assert "PixelTab Lite" in body["summary"]
    assert body["products"][0]["price"] == "24999.00"
    assert body["products"][1]["specifications"]["Battery"] == "Not available"
    assert post_mock.call_count == 1

    # Timeout/network failure -> deterministic fallback
    monkeypatch.setattr(
        gemini_module.requests,
        "post",
        Mock(side_effect=requests.Timeout("timed out")),
    )
    fallback_resp = client.post(
        "/shopping/compare", json={"product_ids": [p1["id"], p2["id"]]}
    )
    assert fallback_resp.status_code == 200
    assert fallback_resp.json()["source"] == "deterministic"

    # Malformed JSON -> deterministic fallback
    bad_response = Mock()
    bad_response.raise_for_status = Mock()
    bad_response.json.return_value = {
        "candidates": [{"content": {"parts": [{"text": "not json"}]}}]
    }
    monkeypatch.setattr(gemini_module.requests, "post", Mock(return_value=bad_response))
    bad_resp = client.post(
        "/shopping/compare", json={"product_ids": [p1["id"], p2["id"]]}
    )
    assert bad_resp.status_code == 200
    assert bad_resp.json()["source"] == "deterministic"


def test_merchant_ownership_enforced_when_updating_specifications(
    comparison_context,
):
    client, merchant_a, merchant_b = comparison_context
    product = _create_product(
        client,
        merchant_a,
        name="Studio Chair",
        category="Furniture",
        price="8999.00",
        stock_quantity=10,
        specifications={"Material": "Mesh", "Colour": "Black"},
    )

    forbidden = client.patch(
        f"/products/{product['id']}",
        json={"specifications": {"Material": "Leather"}},
        headers={"Authorization": f"Bearer {merchant_b['access_token']}"},
    )
    assert forbidden.status_code == 404

    updated = client.patch(
        f"/products/{product['id']}",
        json={"specifications": {"Material": "Mesh", "Weight": "12 kg"}},
        headers={"Authorization": f"Bearer {merchant_a['access_token']}"},
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["specifications"] == {"Material": "Mesh", "Weight": "12 kg"}
