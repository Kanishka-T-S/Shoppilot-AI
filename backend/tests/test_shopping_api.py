import uuid
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app.database import get_engine
from app.init_db import initialize_database
from app.main import app
from app.models import Merchant, Product
from app.routers.shopping import shopping_agent


@pytest.fixture(autouse=True)
def disable_external_ai(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "")


@pytest.fixture(scope="module")
def catalogue_products():
    initialize_database()
    token = uuid.uuid4().hex[:12]
    with Session(get_engine()) as session:
        merchant = Merchant(
            name=f"Shopping Agent Test {token}",
            email=f"shopping-agent-{token}@example.invalid",
        )
        session.add(merchant)
        session.flush()
        merchant_id = merchant.id

        products = [
            Product(
                merchant_id=merchant_id,
                sku=f"agent-laptop-programming-{token}",
                name=f"Programming Laptop {token}",
                description="Laptop for programming and coding",
                price=Decimal("48000.00"),
                category="Laptops",
                stock_quantity=5,
                image_url="https://example.com/programming-laptop.png",
            ),
            Product(
                merchant_id=merchant_id,
                sku=f"agent-laptop-general-{token}",
                name=f"General Laptop {token}",
                description="Everyday portable computer",
                price=Decimal("40000.00"),
                category="Laptops",
                stock_quantity=3,
            ),
            Product(
                merchant_id=merchant_id,
                sku=f"agent-laptop-oos-{token}",
                name=f"Out of Stock Laptop {token}",
                description="Programming laptop",
                price=Decimal("45000.00"),
                category="Laptops",
                stock_quantity=0,
            ),
            Product(
                merchant_id=merchant_id,
                sku=f"agent-laptop-expensive-{token}",
                name=f"Expensive Laptop {token}",
                description="High-end programming laptop",
                price=Decimal("60000.00"),
                category="Laptops",
                stock_quantity=4,
            ),
            Product(
                merchant_id=merchant_id,
                sku=f"agent-projector-oos-{token}",
                name=f"Travel Projector {token}",
                description="Portable projector",
                price=Decimal("9000.00"),
                category="Projectors",
                stock_quantity=0,
            ),
        ]
        session.add_all(products)
        session.commit()
        product_ids = [product.id for product in products]

    yield {"merchant_id": merchant_id, "product_ids": product_ids}

    with Session(get_engine()) as session:
        session.execute(delete(Product).where(Product.merchant_id == merchant_id))
        session.execute(delete(Merchant).where(Merchant.id == merchant_id))
        session.commit()


def test_shopping_chat_returns_ranked_postgres_recommendations(catalogue_products):
    response = TestClient(app).post(
        "/shopping/chat",
        json={"query": "Find me a laptop under ₹50,000 for programming"},
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "success"
    assert body["requirements"]["category"] == "Laptops"
    assert body["requirements"]["max_budget"] == "50000"
    assert 0 < len(body["recommendations"]) <= 5
    assert body["recommendations"][0]["name"].startswith("Programming Laptop")
    assert all(item["stock_quantity"] > 0 for item in body["recommendations"])
    assert all(Decimal(item["price"]) <= Decimal("50000") for item in body["recommendations"])
    assert body["recommendations"][0]["image_url"] == "https://example.com/programming-laptop.png"
    assert "programming" in body["recommendations"][0]["explanation"].lower()


def test_product_catalogue_route_uses_shared_search(catalogue_products):
    response = TestClient(app).get(
        "/products",
        params={
            "q": "programming",
            "category": "Laptops",
            "min_price": "48000",
            "max_price": "48000",
        },
    )

    assert response.status_code == 200
    assert len(response.json()) == 1
    assert response.json()[0]["id"] == str(catalogue_products["product_ids"][0])


def test_chat_explains_missing_budget(catalogue_products):
    response = TestClient(app).post(
        "/shopping/chat",
        json={"query": "Find me a laptop for programming"},
    )

    assert response.status_code == 200
    assert response.json()["status"] == "success"
    assert "No budget was specified" in response.json()["message"]


def test_chat_requests_clarification_when_category_is_unclear():
    response = TestClient(app).post(
        "/shopping/chat",
        json={"query": "Help me please"},
    )

    assert response.status_code == 200
    assert response.json()["status"] == "needs_clarification"
    assert response.json()["recommendations"] == []


def test_chat_handles_no_matches_and_out_of_stock():
    client = TestClient(app)
    no_matches = client.post(
        "/shopping/chat",
        json={"query": "Find a camera under ₹5,000"},
    )
    out_of_stock = client.post(
        "/shopping/chat",
        json={"query": "Find a projector under ₹10,000"},
    )

    assert no_matches.status_code == 200
    assert no_matches.json()["status"] == "no_matches"
    assert no_matches.json()["recommendations"] == []
    assert out_of_stock.status_code == 200
    assert out_of_stock.json()["status"] == "out_of_stock"
    assert out_of_stock.json()["recommendations"] == []


def test_chat_validates_input_and_handles_database_unavailability(monkeypatch):
    client = TestClient(app)
    invalid = client.post("/shopping/chat", json={"query": "  "})
    assert invalid.status_code == 422

    def unavailable(*args, **kwargs):
        raise OperationalError("SELECT", {}, RuntimeError("database unavailable"))

    monkeypatch.setattr(shopping_agent, "recommend", unavailable)
    response = client.post(
        "/shopping/chat",
        json={"query": "Find a laptop"},
    )

    assert response.status_code == 503
    assert response.json()["detail"]["status"] == "unavailable"
