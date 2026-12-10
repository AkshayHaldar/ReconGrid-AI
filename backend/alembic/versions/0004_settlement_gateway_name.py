"""Add gateway_name to razorpay_settlements.

Existing rows are Razorpay payouts, so the column defaults to 'razorpay'. The table keeps its name.

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-10
"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0004"
down_revision: Union[str, Sequence[str], None] = "0003"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("razorpay_settlements") as batch_op:
        batch_op.add_column(
            sa.Column("gateway_name", sa.String(length=32), nullable=False, server_default=sa.text("'razorpay'"))
        )


def downgrade() -> None:
    with op.batch_alter_table("razorpay_settlements") as batch_op:
        batch_op.drop_column("gateway_name")
