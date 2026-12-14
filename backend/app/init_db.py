from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import inspect

from app import models  # noqa: F401
from app.database import get_engine

_BASELINE_REVISION = "0001_core"
_BASELINE_COLUMNS = {
    "merchants": {"id", "name", "email", "created_at"},
    "customers": {"id", "name", "email", "phone", "created_at"},
    "products": {
        "id",
        "merchant_id",
        "sku",
        "name",
        "description",
        "price",
        "category",
        "stock_quantity",
        "image_url",
        "currency",
        "created_at",
    },
    "orders": {
        "id",
        "order_number",
        "customer_id",
        "merchant_id",
        "status",
        "currency",
        "subtotal",
        "total",
        "created_at",
    },
    "order_items": {
        "id",
        "order_id",
        "product_id",
        "quantity",
        "unit_price",
    },
}


def _migration_config() -> Config:
    backend_directory = Path(__file__).resolve().parents[1]
    return Config(str(backend_directory / "alembic.ini"))


def _stamp_existing_schema(config: Config) -> bool:
    engine = get_engine()
    inspector = inspect(engine)
    existing_tables = set(inspector.get_table_names())
    core_tables = set(_BASELINE_COLUMNS)
    present_core_tables = existing_tables & core_tables

    if not present_core_tables:
        return False
    if present_core_tables != core_tables:
        missing_tables = sorted(core_tables - present_core_tables)
        raise RuntimeError(
            "Cannot safely baseline a partial schema; missing tables: "
            + ", ".join(missing_tables)
        )
    if "alembic_version" in existing_tables:
        return False

    for table, expected_columns in _BASELINE_COLUMNS.items():
        actual_columns = {
            column["name"] for column in inspector.get_columns(table)
        }
        missing_columns = expected_columns - actual_columns
        if missing_columns:
            raise RuntimeError(
                f"Cannot safely baseline table {table}; missing columns: "
                + ", ".join(sorted(missing_columns))
            )

    merchant_columns = {
        column["name"] for column in inspector.get_columns("merchants")
    }
    post_baseline_columns = {
        "customers": {"password_hash"},
        "orders": {"idempotency_key", "updated_at"},
        "order_items": {"product_name"},
    }
    has_post_baseline_columns = any(
        expected & {
            column["name"] for column in inspector.get_columns(table)
        }
        for table, expected in post_baseline_columns.items()
    )
    post_baseline_tables = {"merchant_sessions", "customer_sessions", "cart_items"}
    if (
        "password_hash" in merchant_columns
        or has_post_baseline_columns
        or existing_tables & post_baseline_tables
    ):
        raise RuntimeError(
            "Post-baseline schema exists without Alembic history; "
            "inspect it and stamp the correct revision manually."
        )

    command.stamp(config, _BASELINE_REVISION)
    return True


def initialize_database() -> None:
    config = _migration_config()
    _stamp_existing_schema(config)
    command.upgrade(config, "head")


if __name__ == "__main__":
    initialize_database()
    print("Database migrations are up to date.")
