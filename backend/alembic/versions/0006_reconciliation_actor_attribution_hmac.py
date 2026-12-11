"""Add append-only HMAC actor attribution events and checkpoints.

Revision ID: 0006_reconciliation_actor_attribution_hmac
Revises: 0005_reconciliation_actor_attribution
Create Date: 2026-11-29
"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

revision: str = "0006_reconciliation_actor_attribution_hmac"
down_revision: Union[str, Sequence[str], None] = "0005_reconciliation_actor_attribution"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "reconciliation_actor_attributions",
        sa.Column("id", sa.String(length=36), primary_key=True, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "reconciliation_log_id",
            sa.String(length=36),
            sa.ForeignKey("reconciliation_logs.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("actor_id", sa.String(length=255), nullable=False),
        sa.Column("acted_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("action", sa.String(length=32), nullable=False),
        sa.Column("sequence", sa.Integer(), nullable=False),
        sa.Column("idempotency_key", sa.String(length=64), nullable=False),
        sa.Column("key_id", sa.String(length=64), nullable=False),
        sa.Column("previous_hash", sa.String(length=64), nullable=True),
        sa.Column("entry_hash", sa.String(length=64), nullable=False),
        sa.UniqueConstraint(
            "reconciliation_log_id",
            "sequence",
            name="uq_actor_attribution_sequence",
        ),
        sa.UniqueConstraint("idempotency_key", name="uq_actor_attribution_idempotency"),
    )
    op.create_index(
        "ix_actor_attribution_log_sequence",
        "reconciliation_actor_attributions",
        ["reconciliation_log_id", "sequence"],
    )
    op.create_index(
        "ix_reconciliation_actor_attributions_id",
        "reconciliation_actor_attributions",
        ["id"],
    )

    op.create_table(
        "reconciliation_attribution_checkpoints",
        sa.Column("id", sa.String(length=36), primary_key=True, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "reconciliation_log_id",
            sa.String(length=36),
            sa.ForeignKey("reconciliation_logs.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("event_count", sa.Integer(), nullable=False),
        sa.Column("latest_entry_hash", sa.String(length=64), nullable=False),
        sa.Column("key_id", sa.String(length=64), nullable=False),
        sa.Column("reconciliation_entry_hash", sa.String(length=64), nullable=False),
        sa.Column("entry_hash", sa.String(length=64), nullable=False),
        sa.UniqueConstraint(
            "reconciliation_log_id",
            name="uq_actor_attribution_checkpoint_log",
        ),
    )
    op.create_index(
        "ix_reconciliation_attribution_checkpoints_id",
        "reconciliation_attribution_checkpoints",
        ["id"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_reconciliation_attribution_checkpoints_id",
        table_name="reconciliation_attribution_checkpoints",
    )
    op.drop_table("reconciliation_attribution_checkpoints")
    op.drop_index(
        "ix_reconciliation_actor_attributions_id",
        table_name="reconciliation_actor_attributions",
    )
    op.drop_index(
        "ix_actor_attribution_log_sequence",
        table_name="reconciliation_actor_attributions",
    )
    op.drop_table("reconciliation_actor_attributions")
