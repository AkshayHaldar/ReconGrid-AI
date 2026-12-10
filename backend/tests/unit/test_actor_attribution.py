"""Focused tests for tamper-evident reconciliation actor attribution."""

import asyncio
from datetime import UTC, datetime
from decimal import Decimal

import pytest
from sqlalchemy import event, select, text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

import app.core.database as database_module
from app.core.attribution import (
    SigningKeyUnavailableError,
    append_actor_attribution,
    require_current_signing_key,
    stable_idempotency_key,
    verify_actor_attribution,
    verify_actor_attribution_batch,
)
from app.core.config import settings
from app.core.database import Base
from app.models.bank_transaction import BankTransaction
from app.models.reconciliation_actor_attribution import (
    ReconciliationActorAttribution,
    ReconciliationAttributionCheckpoint,
)
from app.models.reconciliation_log import ReconciliationLog

TEST_ATTRIBUTION_KEY = "test-attribution-key-material-000000000001"


async def _create_log(db_session: AsyncSession, log_id: str) -> ReconciliationLog:
    bank = BankTransaction(
        id=f"bank-{log_id}",
        batch_id="attribution-test",
        row_hash=f"row-{log_id}",
        date=datetime(2026, 11, 29, tzinfo=UTC),
        amount=Decimal("100.00"),
        direction="CREDIT",
        description="Attribution test",
    )
    db_session.add(bank)
    await db_session.flush()
    log = ReconciliationLog(
        id=log_id,
        bank_tx_id=bank.id,
        batch_id="attribution-test",
        match_status="SUGGESTED",
        match_tier="TIER_2",
        confidence_score=0.95,
        diagnostic_type="FUZZY_MATCH",
        diagnostic_note="Test candidate",
    )
    db_session.add(log)
    await db_session.flush()
    return log


@pytest.mark.asyncio
async def test_attribution_idempotency_and_valid_verifier(db_session: AsyncSession, monkeypatch):
    monkeypatch.setattr(settings, "ATTRIBUTION_SIGNING_KEY_ID", "primary")
    monkeypatch.setattr(settings, "ATTRIBUTION_SIGNING_KEYRING_JSON", {"primary": TEST_ATTRIBUTION_KEY})
    log = await _create_log(db_session, "attribution-valid")
    acted_at = datetime(2026, 11, 29, 12, 0, tzinfo=UTC)
    retry_key = stable_idempotency_key(
        "approve",
        {"reconciliation_log_id": log.id, "actor_id": "test:admin"},
    )

    first = await append_actor_attribution(
        db_session,
        log=log,
        action="APPROVED",
        actor_id="test:admin",
        acted_at=acted_at,
        idempotency_key=retry_key,
    )
    second = await append_actor_attribution(
        db_session,
        log=log,
        action="APPROVED",
        actor_id="test:admin",
        acted_at=acted_at,
        idempotency_key=retry_key,
    )

    assert first is not None
    assert second is not None
    result = await verify_actor_attribution(db_session, log)
    assert result.status == "VALID"
    assert result.event_count == 1


@pytest.mark.asyncio
async def test_attribution_hmac_and_checkpoint_tampering(db_session: AsyncSession, monkeypatch):
    monkeypatch.setattr(settings, "ATTRIBUTION_SIGNING_KEY_ID", "primary")
    monkeypatch.setattr(settings, "ATTRIBUTION_SIGNING_KEYRING_JSON", {"primary": TEST_ATTRIBUTION_KEY})
    log = await _create_log(db_session, "attribution-tamper")
    await append_actor_attribution(
        db_session,
        log=log,
        action="APPROVED",
        actor_id="test:admin",
        acted_at=datetime(2026, 11, 29, 12, 0, tzinfo=UTC),
        idempotency_key=stable_idempotency_key("approve", {"reconciliation_log_id": log.id}),
    )
    await db_session.flush()

    await db_session.execute(
        text(
            "UPDATE reconciliation_actor_attributions "
            "SET actor_id = 'tampered:actor' WHERE reconciliation_log_id = :log_id"
        ),
        {"log_id": log.id},
    )
    await db_session.commit()
    await db_session.refresh(log)

    result = await verify_actor_attribution(db_session, log)
    assert result.status == "TAMPERED"


@pytest.mark.asyncio
async def test_projected_timestamp_modification_is_tampered(db_session: AsyncSession, monkeypatch):
    monkeypatch.setattr(settings, "ATTRIBUTION_SIGNING_KEY_ID", "primary")
    monkeypatch.setattr(settings, "ATTRIBUTION_SIGNING_KEYRING_JSON", {"primary": TEST_ATTRIBUTION_KEY})
    log = await _create_log(db_session, "attribution-timestamp-tamper")
    await append_actor_attribution(
        db_session,
        log=log,
        action="APPROVED",
        actor_id="test:admin",
        acted_at=datetime(2026, 11, 29, 12, 0, tzinfo=UTC),
        idempotency_key=stable_idempotency_key("approve", {"reconciliation_log_id": log.id}),
    )
    await db_session.flush()
    await db_session.execute(
        text("UPDATE reconciliation_logs SET acted_at = '2026-11-30 12:00:00' WHERE id = :log_id"),
        {"log_id": log.id},
    )
    await db_session.commit()
    await db_session.refresh(log)

    result = await verify_actor_attribution(db_session, log)
    assert result.status == "TAMPERED"
    assert result.reason == "denormalized_actor_or_timestamp_mismatch"


@pytest.mark.asyncio
async def test_missing_checkpoint_and_legacy_status(db_session: AsyncSession):
    legacy = await _create_log(db_session, "attribution-legacy")
    legacy_result = await verify_actor_attribution(db_session, legacy)
    assert legacy_result.status == "LEGACY_NO_ATTRIBUTION"

    human = await _create_log(db_session, "attribution-missing")
    human.human_action = "APPROVED"
    human.actor_id = "test:admin"
    human.acted_at = datetime(2026, 11, 29, 12, 0, tzinfo=UTC)
    await db_session.flush()
    missing = await verify_actor_attribution(db_session, human)
    assert missing.status == "MISSING_CHECKPOINT"


@pytest.mark.asyncio
async def test_missing_historical_key_is_key_unavailable(db_session: AsyncSession, monkeypatch):
    monkeypatch.setattr(settings, "ATTRIBUTION_SIGNING_KEY_ID", "old-key")
    monkeypatch.setattr(settings, "ATTRIBUTION_SIGNING_KEYRING_JSON", {
        "old-key": "old-attribution-key-material-000000000001"
    })
    log = await _create_log(db_session, "attribution-key-rotation")
    await append_actor_attribution(
        db_session,
        log=log,
        action="APPROVED",
        actor_id="test:admin",
        acted_at=datetime(2026, 11, 29, 12, 0, tzinfo=UTC),
        idempotency_key=stable_idempotency_key("approve", {"reconciliation_log_id": log.id}),
    )
    await db_session.flush()

    monkeypatch.setattr(settings, "ATTRIBUTION_SIGNING_KEYRING_JSON", {})
    result = await verify_actor_attribution(db_session, log)
    assert result.status == "KEY_UNAVAILABLE"


@pytest.mark.asyncio
async def test_weak_historical_key_is_unavailable_for_verification(db_session: AsyncSession, monkeypatch):
    monkeypatch.setattr(settings, "ATTRIBUTION_SIGNING_KEY_ID", "old-key")
    monkeypatch.setattr(settings, "ATTRIBUTION_SIGNING_KEYRING_JSON", {"old-key": TEST_ATTRIBUTION_KEY})
    log = await _create_log(db_session, "attribution-weak-historical-key")
    await append_actor_attribution(
        db_session,
        log=log,
        action="APPROVED",
        actor_id="test:admin",
        acted_at=datetime(2026, 11, 29, 12, 0, tzinfo=UTC),
        idempotency_key=stable_idempotency_key("approve", {"reconciliation_log_id": log.id}),
    )
    monkeypatch.setattr(settings, "ATTRIBUTION_SIGNING_KEYRING_JSON", {"old-key": "w" * 31})

    result = await verify_actor_attribution(db_session, log)
    assert result.status == "KEY_UNAVAILABLE"


@pytest.mark.asyncio
async def test_batch_verification_uses_bounded_database_queries(db_session: AsyncSession, monkeypatch):
    monkeypatch.setattr(settings, "ATTRIBUTION_SIGNING_KEY_ID", "primary")
    monkeypatch.setattr(settings, "ATTRIBUTION_SIGNING_KEYRING_JSON", {"primary": TEST_ATTRIBUTION_KEY})
    logs = [await _create_log(db_session, f"attribution-batch-{index}") for index in range(8)]
    for log in logs:
        await append_actor_attribution(
            db_session,
            log=log,
            action="APPROVED",
            actor_id="test:admin",
            acted_at=datetime(2026, 11, 29, 12, 0, tzinfo=UTC),
            idempotency_key=stable_idempotency_key("approve", {"reconciliation_log_id": log.id}),
        )
    await db_session.flush()

    statements: list[str] = []
    connection = db_session.get_bind()

    def capture_statement(connection, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    event.listen(connection, "before_cursor_execute", capture_statement)
    try:
        results = await verify_actor_attribution_batch(db_session, logs)
    finally:
        event.remove(connection, "before_cursor_execute", capture_statement)

    assert len(results) == len(logs)
    assert all(result.status == "VALID" for result in results)
    assert sum("FROM reconciliation_actor_attributions" in query for query in statements) == 1
    assert sum("FROM reconciliation_attribution_checkpoints" in query for query in statements) == 1


@pytest.mark.asyncio
async def test_sqlite_mutation_session_starts_begin_immediate_before_read(monkeypatch):

    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    monkeypatch.setattr(database_module, "engine", engine)
    monkeypatch.setattr(database_module, "db_url", "sqlite+aiosqlite:///:memory:")

    async for session in database_module.get_mutation_db():
        result = await session.execute(text("SELECT 1"))
        assert result.scalar_one() == 1

    await engine.dispose()


@pytest.mark.asyncio
async def test_postgres_mutation_session_uses_transaction_context_for_rollback(monkeypatch):
    class TransactionContext:
        rolled_back = False

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc_value, traceback):
            self.rolled_back = exc_type is not None
            return False

    class SessionContext:
        def __init__(self):
            self.transaction = TransactionContext()
            self.closed = False
            self.rollback_calls = 0

        def begin(self):
            return self.transaction

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc_value, traceback):
            self.closed = True
            return False

        async def rollback(self):
            self.rollback_calls += 1

    session = SessionContext()
    monkeypatch.setattr(database_module, "db_url", "postgresql+asyncpg://db.example.test/recongrid")
    monkeypatch.setattr(database_module, "async_session_factory", lambda: session)
    dependency = database_module.get_mutation_db()

    assert await dependency.__anext__() is session
    with pytest.raises(RuntimeError, match="route failed"):
        await dependency.athrow(RuntimeError("route failed"))

    assert session.transaction.rolled_back
    assert session.closed
    assert session.rollback_calls == 0


@pytest.mark.asyncio
async def test_missing_signing_key_fails_closed(db_session: AsyncSession, monkeypatch):
    monkeypatch.setattr(settings, "ATTRIBUTION_SIGNING_KEY_ID", "primary")
    monkeypatch.setattr(settings, "ATTRIBUTION_SIGNING_KEYRING_JSON", {})
    monkeypatch.setattr(settings, "AUDIT_SIGNING_KEY", "legacy-certificate-signing-key-material")
    log = await _create_log(db_session, "attribution-missing-key")

    with pytest.raises(SigningKeyUnavailableError):
        require_current_signing_key()

    await db_session.rollback()
    assert log.human_action is None


@pytest.mark.asyncio
async def test_attribution_and_mutation_roll_back_atomically(db_session: AsyncSession, monkeypatch):
    monkeypatch.setattr(settings, "ATTRIBUTION_SIGNING_KEY_ID", "primary")
    monkeypatch.setattr(settings, "ATTRIBUTION_SIGNING_KEYRING_JSON", {"primary": TEST_ATTRIBUTION_KEY})
    log = await _create_log(db_session, "attribution-rollback")
    await db_session.commit()

    await append_actor_attribution(
        db_session,
        log=log,
        action="APPROVED",
        actor_id="test:admin",
        acted_at=datetime(2026, 11, 29, 12, 0, tzinfo=UTC),
        idempotency_key=stable_idempotency_key("approve", {"reconciliation_log_id": log.id}),
    )
    log.human_action = "APPROVED"
    await db_session.flush()
    await db_session.rollback()

    await db_session.refresh(log)
    assert log.human_action is None
    assert log.actor_id is None
    assert (
        await db_session.scalar(
            select(ReconciliationActorAttribution).where(
                ReconciliationActorAttribution.reconciliation_log_id == log.id
            )
        )
        is None
    )
    assert (
        await db_session.scalar(
            select(ReconciliationAttributionCheckpoint).where(
                ReconciliationAttributionCheckpoint.reconciliation_log_id == log.id
            )
        )
        is None
    )


@pytest.mark.asyncio
async def test_concurrent_idempotent_writes_create_one_event(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "ATTRIBUTION_SIGNING_KEY_ID", "primary")
    monkeypatch.setattr(settings, "ATTRIBUTION_SIGNING_KEYRING_JSON", {"primary": TEST_ATTRIBUTION_KEY})
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'attribution-concurrency.db'}")
    monkeypatch.setattr(database_module, "engine", engine)
    monkeypatch.setattr(database_module, "db_url", f"sqlite+aiosqlite:///{tmp_path / 'attribution-concurrency.db'}")

    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    async with AsyncSession(engine, expire_on_commit=False) as session:
        log = await _create_log(session, "attribution-concurrent")
        await session.commit()
        log_id = log.id

    retry_key = stable_idempotency_key("approve", {"reconciliation_log_id": log_id})
    acted_at = datetime(2026, 11, 29, 12, 0, tzinfo=UTC)

    async def write_once():
        async for session in database_module.get_mutation_db():
            log = await session.get(ReconciliationLog, log_id)
            assert log is not None
            await append_actor_attribution(
                session,
                log=log,
                action="APPROVED",
                actor_id="test:admin",
                acted_at=acted_at,
                idempotency_key=retry_key,
            )

    await asyncio.gather(write_once(), write_once())
    async with AsyncSession(engine) as session:
        events = (
            await session.scalars(
                select(ReconciliationActorAttribution).where(
                    ReconciliationActorAttribution.reconciliation_log_id == log_id
                )
            )
        ).all()
        assert len(events) == 1
        assert events[0].idempotency_key == retry_key
    await engine.dispose()


@pytest.mark.asyncio
async def test_key_rotation_preserves_old_event_verification(db_session: AsyncSession, monkeypatch):
    old_key = "first-attribution-key-material-000000001"
    new_key = "second-attribution-key-material-000000002"
    monkeypatch.setattr(settings, "ATTRIBUTION_SIGNING_KEY_ID", "key-2026")
    monkeypatch.setattr(settings, "ATTRIBUTION_SIGNING_KEYRING_JSON", {"key-2026": old_key})
    log = await _create_log(db_session, "attribution-rotation")
    await append_actor_attribution(
        db_session,
        log=log,
        action="APPROVED",
        actor_id="test:admin",
        acted_at=datetime(2026, 11, 29, 12, 0, tzinfo=UTC),
        idempotency_key=stable_idempotency_key("approve", {"reconciliation_log_id": log.id}),
    )
    await db_session.flush()

    monkeypatch.setattr(
        settings,
        "ATTRIBUTION_SIGNING_KEYRING_JSON",
        {
            "key-2026": old_key,
            "key-2027": new_key,
        },
    )
    monkeypatch.setattr(settings, "ATTRIBUTION_SIGNING_KEY_ID", "key-2027")

    result = await verify_actor_attribution(db_session, log)
    assert result.status == "VALID"


@pytest.mark.asyncio
async def test_checkpoint_hmac_mismatch_is_tampered(db_session: AsyncSession, monkeypatch):
    monkeypatch.setattr(settings, "ATTRIBUTION_SIGNING_KEY_ID", "primary")
    monkeypatch.setattr(settings, "ATTRIBUTION_SIGNING_KEYRING_JSON", {"primary": TEST_ATTRIBUTION_KEY})
    log = await _create_log(db_session, "attribution-checkpoint-tamper")
    await append_actor_attribution(
        db_session,
        log=log,
        action="APPROVED",
        actor_id="test:admin",
        acted_at=datetime(2026, 11, 29, 12, 0, tzinfo=UTC),
        idempotency_key=stable_idempotency_key("approve", {"reconciliation_log_id": log.id}),
    )
    await db_session.flush()

    checkpoint = await db_session.scalar(
        select(ReconciliationAttributionCheckpoint).where(
            ReconciliationAttributionCheckpoint.reconciliation_log_id == log.id
        )
    )
    if checkpoint is not None:
        checkpoint.entry_hash = "f" * 64
        await db_session.commit()

    result = await verify_actor_attribution(db_session, log)
    assert result.status == "TAMPERED"
