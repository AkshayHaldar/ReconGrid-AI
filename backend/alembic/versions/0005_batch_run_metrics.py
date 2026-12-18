"""Add batch_run_metrics for the measured reconciliation run time.

Revision ID: 0005
Revises: 0004_razorpay_adjustments
Create Date: 2026-12-10
"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0005"
down_revision: Union[str, Sequence[str], None] = "0004_razorpay_adjustments"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "batch_run_metrics",
        sa.Column("batch_id", sa.String(length=64), primary_key=True, nullable=False),
        sa.Column("processing_time_seconds", sa.Numeric(precision=12, scale=4), nullable=False),
        sa.Column("rows_processed", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("batch_run_metrics")
