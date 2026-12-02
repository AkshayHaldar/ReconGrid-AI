"""Add nullable human actor attribution to reconciliation logs.

Revision ID: 0003
Revises: 0002
Create Date: 2026-11-29
"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

revision: str = "0003"
down_revision: Union[str, Sequence[str], None] = "0002"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "reconciliation_logs",
        sa.Column("actor_id", sa.String(length=255), nullable=True),
    )
    op.add_column(
        "reconciliation_logs",
        sa.Column("acted_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    with op.batch_alter_table("reconciliation_logs") as batch_op:
        batch_op.drop_column("acted_at")
        batch_op.drop_column("actor_id")
