"""Persist provider receipts and payment reconciliation leases/audit events.

Revision ID: 0006_payment_reconciliation
Revises: 0005_payment_amount_bigint
"""
from alembic import op
import sqlalchemy as sa

revision = "0006_payment_reconciliation"
down_revision = "0005_payment_amount_bigint"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "payment_attempts",
        sa.Column("razorpay_receipt", sa.String(length=40), nullable=True),
    )
    op.add_column(
        "payment_attempts",
        sa.Column("reconciliation_lease_token", sa.Uuid(), nullable=True),
    )
    op.add_column(
        "payment_attempts",
        sa.Column(
            "reconciliation_lease_until", sa.DateTime(timezone=True), nullable=True
        ),
    )
    op.add_column(
        "payment_attempts",
        sa.Column(
            "reconciliation_count",
            sa.Integer(),
            server_default=sa.text("0"),
            nullable=False,
        ),
    )
    op.add_column(
        "payment_attempts",
        sa.Column("last_reconciled_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_unique_constraint(
        "uq_payment_attempts_razorpay_receipt",
        "payment_attempts",
        ["razorpay_receipt"],
    )
    op.create_table(
        "payment_recovery_events",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("payment_attempt_id", sa.Uuid(), nullable=False),
        sa.Column("actor_customer_id", sa.Uuid(), nullable=True),
        sa.Column("event_type", sa.String(length=40), nullable=False),
        sa.Column("outcome", sa.String(length=40), nullable=False),
        sa.Column("provider_order_id", sa.String(length=64), nullable=True),
        sa.Column("idempotency_key_sha256", sa.String(length=64), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["actor_customer_id"], ["customers.id"], ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(
            ["payment_attempt_id"], ["payment_attempts.id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_payment_recovery_events_attempt_id",
        "payment_recovery_events",
        ["payment_attempt_id"],
    )


def downgrade() -> None:
    raise RuntimeError(
        "Payment reconciliation migration is forward-only to preserve recovery audit history."
    )
