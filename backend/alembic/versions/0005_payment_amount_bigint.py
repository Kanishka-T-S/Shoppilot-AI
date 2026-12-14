"""Expand stored payment subunit amounts to support full order precision.

Revision ID: 0005_payment_amount_bigint
Revises: 0004_razorpay_payments
"""
from alembic import op
import sqlalchemy as sa

revision = "0005_payment_amount_bigint"
down_revision = "0004_razorpay_payments"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.alter_column(
        "payment_attempts",
        "amount_paise",
        existing_type=sa.Integer(),
        type_=sa.BigInteger(),
        existing_nullable=False,
        postgresql_using="amount_paise::bigint",
    )


def downgrade() -> None:
    raise RuntimeError(
        "Payment amount precision migration is forward-only to avoid truncating payment values."
    )
