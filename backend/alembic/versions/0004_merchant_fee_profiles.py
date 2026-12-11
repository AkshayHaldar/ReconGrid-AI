"""Add merchant fee profiles.

Revision ID: 0004_merchant_fee_profiles
Revises: 0003
Create Date: 2026-11-28
"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

revision: str = "0004_merchant_fee_profiles"
down_revision: Union[str, Sequence[str], None] = "0003"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "merchant_fee_profiles",
        sa.Column("id", sa.String(length=36), primary_key=True, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("batch_id", sa.String(length=64), nullable=False),
        sa.Column("rules", sa.JSON(), nullable=False),
        sa.Column("gst_rate", sa.Numeric(precision=5, scale=4), nullable=False),
        sa.Column("apply_tds_194o", sa.Boolean(), nullable=False, server_default=sa.text("true")),
    )
    op.create_index("ix_merchant_fee_profiles_id", "merchant_fee_profiles", ["id"])
    op.create_index("ix_merchant_fee_profiles_batch_id", "merchant_fee_profiles", ["batch_id"], unique=True)


def downgrade() -> None:
    op.drop_index("ix_merchant_fee_profiles_batch_id", table_name="merchant_fee_profiles")
    op.drop_index("ix_merchant_fee_profiles_id", table_name="merchant_fee_profiles")
    op.drop_table("merchant_fee_profiles")
