"""Add merchant password hashes and revocable bearer sessions.

Revision ID: 0002_auth
Revises: 0001_core
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect

revision = "0002_auth"
down_revision = "0001_core"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "merchants",
        sa.Column("password_hash", sa.String(length=255), nullable=True),
    )
    op.create_table(
        "merchant_sessions",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("merchant_id", sa.Uuid(), nullable=False),
        sa.Column("token_hash", sa.String(length=64), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["merchant_id"], ["merchants.id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "token_hash", name="uq_merchant_sessions_token_hash"
        ),
    )
    op.create_index(
        "ix_merchant_sessions_merchant_id",
        "merchant_sessions",
        ["merchant_id"],
    )

    check_constraints = {
        constraint["name"]
        for constraint in inspect(op.get_bind()).get_check_constraints("products")
    }
    if (
        "ck_products_inventory_nonnegative" in check_constraints
        and "ck_products_stock_nonnegative" not in check_constraints
    ):
        op.execute(
            "ALTER TABLE products RENAME CONSTRAINT "
            "ck_products_inventory_nonnegative TO ck_products_stock_nonnegative"
        )


def downgrade() -> None:
    raise RuntimeError(
        "Merchant authentication migrations are forward-only to protect session and credential data."
    )
