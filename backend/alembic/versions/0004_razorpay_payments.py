"""Add Razorpay payment attempts and auditable webhook events.

Revision ID: 0004_razorpay_payments
Revises: 0003_cart_orders
"""
from alembic import op
import sqlalchemy as sa

revision = "0004_razorpay_payments"
down_revision = "0003_cart_orders"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "orders",
        sa.Column(
            "payment_status",
            sa.String(length=16),
            server_default=sa.text("'unpaid'"),
            nullable=False,
        ),
    )
    op.add_column(
        "orders", sa.Column("paid_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.add_column(
        "orders",
        sa.Column(
            "payment_attention_required",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
    )
    op.create_check_constraint(
        "ck_orders_payment_status_valid",
        "orders",
        "payment_status IN ('unpaid', 'pending', 'failed', 'paid')",
    )
    op.create_table(
        "payment_attempts",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("order_id", sa.Uuid(), nullable=False),
        sa.Column("attempt_number", sa.Integer(), nullable=False),
        sa.Column("idempotency_key", sa.String(length=128), nullable=False),
        sa.Column("razorpay_order_id", sa.String(length=64), nullable=True),
        sa.Column("razorpay_payment_id", sa.String(length=64), nullable=True),
        sa.Column("amount_paise", sa.Integer(), nullable=False),
        sa.Column("currency", sa.String(length=3), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("failure_code", sa.String(length=100), nullable=True),
        sa.Column("failure_description", sa.String(length=500), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("amount_paise > 0", name="ck_payment_attempts_amount_positive"),
        sa.CheckConstraint(
            "attempt_number > 0", name="ck_payment_attempts_number_positive"
        ),
        sa.CheckConstraint(
            "status IN ('creating', 'pending', 'failed', 'paid', 'unresolved')",
            name="ck_payment_attempts_status_valid",
        ),
        sa.ForeignKeyConstraint(["order_id"], ["orders.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "order_id", "idempotency_key", name="uq_payment_attempts_order_key"
        ),
        sa.UniqueConstraint(
            "order_id", "attempt_number", name="uq_payment_attempts_order_number"
        ),
        sa.UniqueConstraint(
            "razorpay_order_id", name="uq_payment_attempts_razorpay_order"
        ),
        sa.UniqueConstraint(
            "razorpay_payment_id", name="uq_payment_attempts_razorpay_payment"
        ),
    )
    op.create_index(
        "ix_payment_attempts_order_id", "payment_attempts", ["order_id"]
    )
    op.create_table(
        "payment_webhook_events",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("event_id", sa.String(length=128), nullable=False),
        sa.Column("event_type", sa.String(length=100), nullable=False),
        sa.Column("payment_attempt_id", sa.Uuid(), nullable=True),
        sa.Column("razorpay_order_id", sa.String(length=64), nullable=True),
        sa.Column("razorpay_payment_id", sa.String(length=64), nullable=True),
        sa.Column("payload_sha256", sa.String(length=64), nullable=False),
        sa.Column("processing_status", sa.String(length=32), nullable=False),
        sa.Column("processing_error", sa.String(length=500), nullable=True),
        sa.Column(
            "received_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("processed_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["payment_attempt_id"],
            ["payment_attempts.id"],
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("event_id", name="uq_payment_webhook_events_event_id"),
    )
    op.create_index(
        "ix_payment_webhook_events_attempt_id",
        "payment_webhook_events",
        ["payment_attempt_id"],
    )


def downgrade() -> None:
    raise RuntimeError(
        "Payment migrations are forward-only to preserve payment and audit history."
    )
