from sqlalchemy import func, inspect, select, text

from app.database import get_engine
from app.init_db import initialize_database
from app.models import (
    CartItem,
    Customer,
    CustomerSession,
    Merchant,
    Order,
    OrderItem,
    PaymentAttempt,
    PaymentCapture,
    PaymentRecoveryEvent,
    PaymentWebhookEvent,
    Product,
)


def test_database_initialization_is_idempotent_and_preserves_core_rows():
    engine = get_engine()
    models = (
        Merchant,
        Product,
        Customer,
        Order,
        OrderItem,
        CartItem,
        CustomerSession,
        PaymentAttempt,
        PaymentCapture,
        PaymentRecoveryEvent,
        PaymentWebhookEvent,
    )
    with engine.connect() as connection:
        before = {
            model.__tablename__: connection.scalar(
                select(func.count()).select_from(model.__table__)
            )
            for model in models
        }

    initialize_database()

    inspector = inspect(engine)
    assert "alembic_version" in inspector.get_table_names()
    assert {"password_hash"} <= {
        column["name"] for column in inspector.get_columns("merchants")
    }
    assert "merchant_sessions" in inspector.get_table_names()
    assert {"password_hash"} <= {
        column["name"] for column in inspector.get_columns("customers")
    }
    assert {"customer_sessions", "cart_items"} <= set(inspector.get_table_names())
    assert {
        "idempotency_key",
        "updated_at",
        "payment_status",
        "paid_at",
        "payment_attention_required",
    } <= {column["name"] for column in inspector.get_columns("orders")}
    assert {
        "payment_attempts",
        "payment_captures",
        "payment_webhook_events",
        "payment_recovery_events",
    } <= set(
        inspector.get_table_names()
    )
    with engine.connect() as connection:
        after = {
            model.__tablename__: connection.scalar(
                select(func.count()).select_from(model.__table__)
            )
            for model in models
        }
        revision = connection.scalar(text("SELECT version_num FROM alembic_version"))
    assert after == before
    assert {"specifications"} <= {
        column["name"] for column in inspector.get_columns("products")
    }
    assert revision == "0008_product_specifications"

    with engine.connect() as connection:
        paid_attempt_payment_ids = set(
            connection.scalars(
                select(PaymentAttempt.razorpay_payment_id).where(
                    PaymentAttempt.status == "paid",
                    PaymentAttempt.razorpay_payment_id.is_not(None),
                )
            ).all()
        )
        persisted_capture_ids = set(
            connection.scalars(
                select(PaymentCapture.razorpay_payment_id)
            ).all()
        )
    assert paid_attempt_payment_ids <= persisted_capture_ids
