"""Add bank accounts and associate existing transactions with the default account."""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0005_bank_accounts"
down_revision: Union[str, Sequence[str], None] = "0004_razorpay_adjustments"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "bank_accounts",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("name", sa.String(length=128), nullable=False),
        sa.Column("batch_id", sa.String(length=64), nullable=False, server_default="default"),
        sa.Column("bank_name", sa.String(length=128), nullable=False),
        sa.Column("account_number_last4", sa.String(length=4), nullable=False),
        sa.Column("ifsc", sa.String(length=11), nullable=True),
        sa.Column("is_default", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("name"),
    )
    op.create_index("ix_bank_accounts_id", "bank_accounts", ["id"])
    op.create_table(
        "settlement_claim_locks",
        sa.Column("lock_key", sa.String(length=32), primary_key=True, nullable=False),
        sa.Column("touched_at", sa.DateTime(timezone=True), nullable=False),
    )
    # Both SQLite and PostgreSQL support this conflict form. It keeps recovery
    # runs from failing after a partially completed deployment.
    op.execute(sa.text("INSERT INTO settlement_claim_locks (lock_key, touched_at) VALUES ('global', CURRENT_TIMESTAMP) ON CONFLICT (lock_key) DO NOTHING"))
    op.execute(sa.text("INSERT INTO bank_accounts (id, name, batch_id, bank_name, account_number_last4, is_default, is_active, created_at, updated_at) VALUES ('00000000-0000-0000-0000-000000000001', 'Primary account', 'default', 'Unspecified', '0000', true, true, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP) ON CONFLICT (id) DO NOTHING"))
    op.add_column("bank_transactions", sa.Column("bank_account_id", sa.String(length=36), nullable=True))
    op.create_index("ix_bank_transactions_bank_account_id", "bank_transactions", ["bank_account_id"])
    with op.batch_alter_table("bank_transactions") as batch_op:
        batch_op.create_foreign_key("fk_bank_transactions_bank_account_id", "bank_accounts", ["bank_account_id"], ["id"], ondelete="SET NULL")
    op.execute(sa.text("UPDATE bank_transactions SET bank_account_id = '00000000-0000-0000-0000-000000000001' WHERE bank_account_id IS NULL"))


def downgrade() -> None:
    with op.batch_alter_table("bank_transactions") as batch_op:
        batch_op.drop_constraint("fk_bank_transactions_bank_account_id", type_="foreignkey")
    op.drop_index("ix_bank_transactions_bank_account_id", table_name="bank_transactions")
    op.drop_column("bank_transactions", "bank_account_id")
    op.drop_table("bank_accounts")
    op.drop_table("settlement_claim_locks")
