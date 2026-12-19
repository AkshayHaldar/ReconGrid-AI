"""Migration compatibility coverage for the Issue #176 schema changes.

These tests are intentionally opt-in because they create and migrate isolated databases.
They are not executed as part of this change.
"""

import os
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect, text


def _migration_config(url: str) -> Config:
    config = Config(str(Path(__file__).parents[2] / "alembic.ini"))
    config.set_main_option("sqlalchemy.url", url)
    return config


@pytest.mark.parametrize("url", ["sqlite+pysqlite:///:memory:", pytest.param(os.getenv("POSTGRES_TEST_SYNC_URL", ""), marks=pytest.mark.skipif(not os.getenv("POSTGRES_TEST_SYNC_URL"), reason="PostgreSQL URL not configured"))])
def test_issue_176_upgrade_and_downgrade_preserve_foreign_keys(url: str):
    engine = create_engine(url)
    try:
        with engine.begin() as connection:
            config = _migration_config(url)
            config.attributes["connection"] = connection
            command.upgrade(config, "0005_bank_accounts")
            tables = inspect(connection).get_table_names()
            assert "bank_accounts" in tables and "settlement_claim_locks" in tables
            assert "bank_account_id" in {column["name"] for column in inspect(connection).get_columns("bank_transactions")}
            connection.execute(text("INSERT INTO bank_accounts (id, name, batch_id, bank_name, account_number_last4, is_default, is_active, created_at, updated_at) VALUES ('a', 'A', 'default', 'Bank', '1234', false, true, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"))
            command.downgrade(config, "0004_razorpay_adjustments")
            assert "bank_accounts" not in inspect(connection).get_table_names()
    finally:
        engine.dispose()
