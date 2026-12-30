"""Migration 0005 on a database that already holds rows written under the global row_hash index.

Alembic runs in a subprocess, the way "alembic upgrade head" runs in docker-compose. With --postgres the
PostgreSQL test database is emptied and rebuilt from the migrations; later tests recreate their tables.
"""

import io
import os
import subprocess
import sys

import pytest
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from fastapi import UploadFile
from sqlalchemy import MetaData, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker, create_async_engine

from app.core.database import Base, json_dumps
from app.services.ingestion import IngestionService
from app.utils.csv_parser import BankCsvParser

BACKEND_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
STATEMENT = (
    "Date,Chq/Ref No.,Narration,Deposit Amt.,Withdrawal Amt.\n"
    "24/08/2026,,BANK CHARGES,0.00,177.00\n"
    "24/08/2026,,BANK CHARGES,0.00,177.00\n"
)
INSERT_TX = text(
    "INSERT INTO bank_transactions (id, created_at, updated_at, batch_id, row_hash, date, amount, direction, "
    "description, raw_csv_row) VALUES (:id, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP, :batch, :hash, CURRENT_TIMESTAMP, "
    "177.00, 'DEBIT', 'BANK CHARGES', '{}')"
)
INSERT_LOG = text(
    "INSERT INTO reconciliation_logs (id, created_at, updated_at, batch_id, bank_tx_id, match_status, match_tier, "
    "delta_amount, diagnostic_type, diagnostic_note, matched_at, superseded, entry_hash) VALUES ('old-log', "
    "CURRENT_TIMESTAMP, CURRENT_TIMESTAMP, 'default', 'old-tx', 'EXCEPTION', 'TIER_3', 0, 'UNRESOLVED', '', "
    "CURRENT_TIMESTAMP, FALSE, '')"
)


def _alembic(url: str, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-m", "alembic", *args],
        cwd=BACKEND_DIR,
        env={**os.environ, "DATABASE_URL": url},
        capture_output=True,
        text=True,
        timeout=120,
    )


def _upgrade(url: str, revision: str) -> None:
    done = _alembic(url, "upgrade", revision)
    assert done.returncode == 0, done.stderr


async def _drop_everything(engine: AsyncEngine) -> None:
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
        await conn.execute(text("DROP TABLE IF EXISTS alembic_version"))


@pytest.fixture
async def migration_database(pytestconfig: pytest.Config, tmp_path):
    url = os.environ.get("TEST_DATABASE_URL")
    if not url and pytestconfig.getoption("--postgres", default=False):
        url = os.environ["POSTGRES_TEST_DATABASE_URL"]
    is_postgres = bool(url) and url.startswith("postgresql")
    if not is_postgres:
        url = f"sqlite+aiosqlite:///{tmp_path / 'legacy.db'}"
    engine = create_async_engine(url, json_serializer=json_dumps)
    if is_postgres:
        await _drop_everything(engine)
    yield url, engine
    if is_postgres:
        await _drop_everything(engine)
    await engine.dispose()


async def _execute(engine: AsyncEngine, statement, **params):
    async with engine.begin() as conn:
        result = await conn.execute(statement, params)
        return result.fetchall() if result.returns_rows else None


async def _bank_table_drift(engine: AsyncEngine) -> list:
    """Differences between the migrated bank_transactions table and the model."""

    def compare(connection):
        only_bank = MetaData()
        Base.metadata.tables["bank_transactions"].to_metadata(only_bank)
        context = MigrationContext.configure(
            connection,
            opts={"include_name": lambda name, kind, _: kind != "table" or name == "bank_transactions"},
        )
        return compare_metadata(context, only_bank)

    async with engine.connect() as conn:
        return await conn.run_sync(compare)


async def _upload(engine: AsyncEngine, batch_id: str) -> tuple[int, int]:
    sessions = async_sessionmaker(engine, expire_on_commit=False, autoflush=False)
    async with sessions.begin() as session:
        file = UploadFile(filename="statement.csv", file=io.BytesIO(STATEMENT.encode()))
        result = await IngestionService(session).ingest_statement(file, batch_id=batch_id)
    return result.inserted_count, result.duplicate_count


async def test_upgrade_keeps_existing_rows_and_recognises_them_on_reupload(migration_database):
    url, engine = migration_database
    _upgrade(url, "0002")
    # What main stored for this statement: one of the two identical rows, with the unsuffixed hash.
    old_hash = next(BankCsvParser.parse_csv_stream(iter(STATEMENT.splitlines(keepends=True))))["row_hash"]
    await _execute(engine, INSERT_TX, id="old-tx", batch="default", hash=old_hash)
    await _execute(engine, INSERT_LOG)
    with pytest.raises(IntegrityError):
        await _execute(engine, INSERT_TX, id="other", batch="hdfc", hash=old_hash)

    _upgrade(url, "0005")

    assert await _execute(engine, text("SELECT id, batch_id, row_hash FROM bank_transactions")) == [
        ("old-tx", "default", old_hash)
    ]
    assert await _execute(engine, text("SELECT id, bank_tx_id FROM reconciliation_logs")) == [("old-log", "old-tx")]
    assert await _bank_table_drift(engine) == []
    # Same batch: the stored row is a duplicate and only the row that used to be dropped is added.
    assert await _upload(engine, "default") == (1, 1)
    assert await _upload(engine, "default") == (0, 2)
    assert await _upload(engine, "hdfc") == (2, 0)
    with pytest.raises(IntegrityError):
        await _execute(engine, INSERT_TX, id="clash", batch="default", hash=old_hash)


async def test_downgrade_refuses_while_batches_share_a_row_and_works_afterwards(migration_database):
    url, engine = migration_database
    _upgrade(url, "0005")
    await _execute(engine, INSERT_TX, id="a", batch="hdfc", hash="shared")
    await _execute(engine, INSERT_TX, id="b", batch="icici", hash="shared")

    refused = _alembic(url, "downgrade", "0004_razorpay_adjustments")

    assert refused.returncode != 0
    assert "1 row_hash value(s) exist in more than one batch" in refused.stderr
    assert "0005" in _alembic(url, "current").stdout
    assert await _bank_table_drift(engine) == []

    await _execute(engine, text("DELETE FROM bank_transactions WHERE id = 'b'"))
    done = _alembic(url, "downgrade", "0004_razorpay_adjustments")
    assert done.returncode == 0, done.stderr
    with pytest.raises(IntegrityError):
        await _execute(engine, INSERT_TX, id="b", batch="icici", hash="shared")
    _upgrade(url, "0005")
    await _execute(engine, INSERT_TX, id="b", batch="icici", hash="shared")
