"""Add razorpay_adjustments for settlement adjustments and dispute holdbacks.

Revision ID: 0004_razorpay_adjustments
Revises: 0003
Create Date: 2026-11-28
"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0004_razorpay_adjustments"
down_revision: Union[str, Sequence[str], None] = "0003"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "razorpay_adjustments",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("adjustment_id", sa.String(length=64), nullable=False),
        sa.Column("entity_id", sa.String(length=64), nullable=True),
        sa.Column("settlement_id", sa.String(length=64), nullable=True),
        sa.Column("type", sa.String(length=16), nullable=False),
        sa.Column("amount", sa.Numeric(18, 2), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("raw_payload", sa.JSON(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_razorpay_adjustments_id", "razorpay_adjustments", ["id"])
    op.create_index(
        "ix_razorpay_adjustments_adjustment_id", "razorpay_adjustments", ["adjustment_id"], unique=True
    )
    op.create_index("ix_razorpay_adjustments_entity_id", "razorpay_adjustments", ["entity_id"])
    op.create_index("ix_razorpay_adjustments_settlement_id", "razorpay_adjustments", ["settlement_id"])


def downgrade() -> None:
    op.drop_table("razorpay_adjustments")
