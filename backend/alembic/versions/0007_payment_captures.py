"""Persist every distinct captured Razorpay payment ID.

Revision ID: 0007_payment_captures
Revises: 0006_payment_reconciliation
"""
import uuid

from alembic import op
import sqlalchemy as sa

revision = "0007_payment_captures"
down_revision = "0006_payment_reconciliation"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "payment_captures",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("payment_attempt_id", sa.Uuid(), nullable=False),
        sa.Column("razorpay_payment_id", sa.String(length=64), nullable=False),
        sa.Column("amount_paise", sa.BigInteger(), nullable=False),
        sa.Column("currency", sa.String(length=3), nullable=False),
        sa.Column("source", sa.String(length=40), nullable=False),
        sa.Column(
            "captured_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "amount_paise > 0", name="ck_payment_captures_amount_positive"
        ),
        sa.ForeignKeyConstraint(
            ["payment_attempt_id"],
            ["payment_attempts.id"],
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "razorpay_payment_id", name="uq_payment_captures_payment_id"
        ),
    )
    op.create_index(
        "ix_payment_captures_attempt_id",
        "payment_captures",
        ["payment_attempt_id"],
    )

    connection = op.get_bind()
    existing_captures = connection.execute(
        sa.text(
            """
            SELECT id, razorpay_payment_id, amount_paise, currency
            FROM payment_attempts
            WHERE status = 'paid' AND razorpay_payment_id IS NOT NULL
            """
        )
    ).mappings()
    for capture in existing_captures:
        connection.execute(
            sa.text(
                """
                INSERT INTO payment_captures (
                    id, payment_attempt_id, razorpay_payment_id,
                    amount_paise, currency, source
                )
                VALUES (
                    :capture_id, :attempt_id, :payment_id,
                    :amount_paise, :currency, 'migration_backfill'
                )
                """
            ),
            {
                "capture_id": uuid.uuid4(),
                "attempt_id": capture["id"],
                "payment_id": capture["razorpay_payment_id"],
                "amount_paise": capture["amount_paise"],
                "currency": capture["currency"],
            },
        )


def downgrade() -> None:
    raise RuntimeError(
        "Payment capture migration is forward-only to preserve payment audit history."
    )
