"""Add nullable JSONB specifications column to products.

Revision ID: 0008_product_specifications
Revises: 0007_payment_captures
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0008_product_specifications"
down_revision = "0007_payment_captures"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "products",
        sa.Column(
            "specifications",
            postgresql.JSONB(astext_type=sa.Text()).with_variant(sa.JSON(), "sqlite"),
            nullable=True,
        ),
    )


def downgrade() -> None:
    op.drop_column("products", "specifications")
