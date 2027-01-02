"""Add reconciliation_log_settlements so batched payouts keep every settlement link.

Revision ID: 0005_log_settlements
Revises: 0004_razorpay_adjustments
Create Date: 2026-12-18
"""

import re
import uuid
from datetime import UTC, datetime
from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0005_log_settlements"
down_revision: Union[str, Sequence[str], None] = "0004_razorpay_adjustments"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_NOTE_LEG = re.compile(r"(?:payouts: | \+ )(\S+) \(")


def upgrade() -> None:
    table = op.create_table(
        "reconciliation_log_settlements",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("reconciliation_log_id", sa.String(length=36), nullable=False),
        sa.Column("rzp_settlement_id", sa.String(length=36), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["reconciliation_log_id"], ["reconciliation_logs.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["rzp_settlement_id"], ["razorpay_settlements.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("reconciliation_log_id", "rzp_settlement_id", name="uq_log_settlement"),
    )
    op.create_index("ix_reconciliation_log_settlements_reconciliation_log_id", table.name, ["reconciliation_log_id"])
    op.create_index("ix_reconciliation_log_settlements_rzp_settlement_id", table.name, ["rzp_settlement_id"])
    op.create_index("ix_reconciliation_log_settlements_id", table.name, ["id"])

    # Backfill: a batched log only has its first payout in rzp_settlement_id. The other payouts were written
    # into the diagnostic note ("... payouts: A (Rs x) + B (Rs y)"), so read them back from there, keeping
    # only ids that exist. If the note does not name the stored payout first, only that payout is linked.
    connection = op.get_bind()
    known = {
        row[0]: row[1] for row in connection.execute(sa.text("SELECT settlement_id, id FROM razorpay_settlements"))
    }
    logs = connection.execute(
        sa.text(
            "SELECT id, rzp_settlement_id, diagnostic_note FROM reconciliation_logs "
            "WHERE diagnostic_type = 'BATCHED_SETTLEMENT' AND rzp_settlement_id IS NOT NULL"
        )
    ).fetchall()
    now = datetime.now(UTC)
    rows = []
    for log_id, primary_id, note in logs:
        legs = [primary_id]
        named = _NOTE_LEG.findall(note or "")
        if named and known.get(named[0]) == primary_id:
            legs += [known[name] for name in named[1:] if name in known and known[name] not in legs]
        for position, settlement_id in enumerate(legs):
            rows.append(
                {
                    "id": str(uuid.uuid4()),
                    "reconciliation_log_id": log_id,
                    "rzp_settlement_id": settlement_id,
                    "position": position,
                    "created_at": now,
                    "updated_at": now,
                }
            )
    if rows:
        op.bulk_insert(table, rows)


def downgrade() -> None:
    op.drop_table("reconciliation_log_settlements")
