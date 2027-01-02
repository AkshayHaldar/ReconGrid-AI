"""Make bank_transactions.row_hash unique per batch instead of across all batches.

Existing rows keep their hashes. The old index was stricter, so they always satisfy the new one.

Revision ID: 0005
Revises: 0004_razorpay_adjustments
Create Date: 2026-11-30
"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import context, op

# revision identifiers, used by Alembic.
revision: str = "0005"
down_revision: Union[str, Sequence[str], None] = "0004_razorpay_adjustments"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_index("uq_bank_transactions_batch_row_hash", "bank_transactions", ["batch_id", "row_hash"], unique=True)
    op.drop_index("ix_bank_transactions_row_hash", table_name="bank_transactions")


def downgrade() -> None:
    # The old global index cannot hold a row that two batches share. Stop before changing anything
    # rather than deciding which batch loses its transaction.
    if not context.is_offline_mode():
        shared = (
            op.get_bind()
            .execute(
                sa.text(
                    "SELECT COUNT(*) FROM (SELECT row_hash FROM bank_transactions "
                    "GROUP BY row_hash HAVING COUNT(*) > 1) AS shared_hashes"
                )
            )
            .scalar_one()
        )
        if shared:
            raise RuntimeError(
                f"Cannot downgrade: {shared} row_hash value(s) exist in more than one batch. "
                "Delete the extra batch rows first."
            )
    op.create_index("ix_bank_transactions_row_hash", "bank_transactions", ["row_hash"], unique=True)
    op.drop_index("uq_bank_transactions_batch_row_hash", table_name="bank_transactions")
