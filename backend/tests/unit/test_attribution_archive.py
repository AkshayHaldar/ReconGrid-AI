"""Tests for independently signed attribution-checkpoint archive exports."""

import json
from datetime import UTC, datetime
from decimal import Decimal

import httpx
import pytest
from sqlalchemy import event, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.attribution import append_actor_attribution, stable_idempotency_key
from app.core.config import settings
from app.main import app
from app.models.bank_transaction import BankTransaction
from app.models.reconciliation_log import ReconciliationLog
from app.services.attribution_archive import (
    ArchiveNotConfiguredError,
    ArchiveUnverifiableError,
    _local_snapshot,
    _make_envelope,
    _verify_envelope,
    export_attribution_archive,
    verify_external_archive_coverage,
)
from tests.api_client import authenticated_client

ATTRIBUTION_KEY = "test-attribution-signing-material-00000000001"
ARCHIVE_KEY = "test-archive-signing-material-000000000001"
ARCHIVE_TOKEN = "test-archive-authentication-material-000001"
BATCH_ID = "archive-test-batch"


def _configure_archive(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "AUDIT_SIGNING_KEY", "")
    monkeypatch.setattr(settings, "ATTRIBUTION_SIGNING_KEY_ID", "attribution-test")
    monkeypatch.setattr(
        settings,
        "ATTRIBUTION_SIGNING_KEYRING_JSON",
        {"attribution-test": ATTRIBUTION_KEY},
    )
    monkeypatch.setattr(settings, "ATTRIBUTION_ARCHIVE_SIGNING_KEY_ID", "archive-test")
    monkeypatch.setattr(
        settings,
        "ATTRIBUTION_ARCHIVE_SIGNING_KEYRING_JSON",
        {"archive-test": ARCHIVE_KEY},
    )
    monkeypatch.setattr(settings, "ATTRIBUTION_ARCHIVE_URL", "https://archive.example.test")
    monkeypatch.setattr(
        settings,
        "ATTRIBUTION_ARCHIVE_ALLOWED_HOSTS",
        ["archive.example.test"],
    )
    monkeypatch.setattr(settings, "ATTRIBUTION_ARCHIVE_AUTH_TOKEN", ARCHIVE_TOKEN)


async def _create_attributed_log(session: AsyncSession, suffix: str = "test") -> ReconciliationLog:
    bank = BankTransaction(
        id=f"bank-archive-{suffix}",
        batch_id=BATCH_ID,
        row_hash=f"archive-row-hash-{suffix}",
        date=datetime(2026, 11, 29, tzinfo=UTC),
        amount=Decimal("100.00"),
        direction="CREDIT",
        description="Archive test",
    )
    session.add(bank)
    await session.flush()
    log = ReconciliationLog(
        id=f"log-archive-{suffix}",
        bank_tx_id=bank.id,
        batch_id=BATCH_ID,
        match_status="SUGGESTED",
        match_tier="TIER_2",
        confidence_score=0.95,
        diagnostic_type="FUZZY_MATCH",
        diagnostic_note="Archive test",
        human_action="APPROVED",
    )
    session.add(log)
    await session.flush()
    await append_actor_attribution(
        session,
        log=log,
        action="APPROVED",
        actor_id="test:admin",
        acted_at=datetime(2026, 11, 29, 12, 0, tzinfo=UTC),
        idempotency_key=stable_idempotency_key("approve", {"reconciliation_log_id": log.id}),
    )
    await session.flush()
    return log


def _archive_transport():
    stored: dict[str, dict] = {}
    requests: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        assert request.url.scheme == "https"
        assert request.headers["authorization"] == f"Bearer {ARCHIVE_TOKEN}"
        if request.method == "POST":
            envelope = json.loads(request.content)
            export_id = envelope["export_id"]
            if export_id in stored:
                assert stored[export_id]["payload"] == envelope["payload"]
            else:
                stored[export_id] = envelope
            return httpx.Response(200, json={"export_id": export_id})
        if request.url.path.endswith("/latest"):
            if not stored:
                return httpx.Response(404)
            envelope = list(stored.values())[-1]
            return httpx.Response(200, json=envelope)
        export_id = request.url.path.rsplit("/", 1)[-1]
        envelope = stored.get(export_id)
        return httpx.Response(404) if envelope is None else httpx.Response(200, json=envelope)

    return httpx.MockTransport(handle), stored, requests


@pytest.mark.asyncio
async def test_archive_export_is_idempotent_signed_and_readback_verified(
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
):
    _configure_archive(monkeypatch)
    await _create_attributed_log(db_session)
    transport, stored, requests = _archive_transport()

    first = await export_attribution_archive(db_session, BATCH_ID, transport=transport)
    second = await export_attribution_archive(db_session, BATCH_ID, transport=transport)

    assert first.status == "CURRENT"
    assert first.deletion_protection_verified is True
    assert first.export_id == second.export_id
    assert len(stored) == 1
    assert len([request for request in requests if request.method == "POST"]) == 2
    assert all(request.headers["idempotency-key"] == first.export_id for request in requests if request.method == "POST")


@pytest.mark.asyncio
async def test_local_archive_snapshot_batches_attribution_verification_queries(
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
):
    _configure_archive(monkeypatch)
    for index in range(8):
        await _create_attributed_log(db_session, str(index))
    await db_session.flush()

    statements: list[str] = []
    connection = db_session.get_bind()

    def capture_statement(connection, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    event.listen(connection, "before_cursor_execute", capture_statement)
    try:
        payload, integrity_valid = await _local_snapshot(db_session, BATCH_ID)
    finally:
        event.remove(connection, "before_cursor_execute", capture_statement)

    assert integrity_valid
    assert payload["checkpoint_count"] == 8
    assert sum("FROM reconciliation_actor_attributions" in query for query in statements) == 1
    assert sum("FROM reconciliation_attribution_checkpoints" in query for query in statements) == 1


@pytest.mark.asyncio
async def test_archive_coverage_batches_archived_checkpoint_head_queries(
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
):
    _configure_archive(monkeypatch)
    for index in range(8):
        await _create_attributed_log(db_session, str(index))
    transport, _, _ = _archive_transport()
    await export_attribution_archive(db_session, BATCH_ID, transport=transport)

    statements: list[str] = []
    connection = db_session.get_bind()

    def capture_statement(connection, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    event.listen(connection, "before_cursor_execute", capture_statement)
    try:
        coverage = await verify_external_archive_coverage(db_session, BATCH_ID, transport=transport)
    finally:
        event.remove(connection, "before_cursor_execute", capture_statement)

    assert coverage.status == "CURRENT"
    assert sum("FROM reconciliation_actor_attributions" in query for query in statements) == 2


def test_archive_rejects_weak_historical_verification_keys():
    weak_key = "w" * 31
    payload = {"batch_id": BATCH_ID, "checkpoint_count": 0, "checkpoints": []}
    envelope = _make_envelope(payload, "historical-weak", weak_key)

    with pytest.raises(ArchiveUnverifiableError, match="unavailable"):
        _verify_envelope(envelope, {"historical-weak": weak_key}, BATCH_ID)


@pytest.mark.asyncio
async def test_archive_signature_tampering_never_reports_success(
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
):
    _configure_archive(monkeypatch)
    await _create_attributed_log(db_session)
    _, stored, _ = _archive_transport()

    def tamper_readback(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            envelope = json.loads(request.content)
            stored[envelope["export_id"]] = envelope
            return httpx.Response(200, json={"export_id": envelope["export_id"]})
        export_id = request.url.path.rsplit("/", 1)[-1]
        envelope = dict(stored[export_id])
        envelope["signature"] = "0" * 64
        return httpx.Response(200, json=envelope)

    with pytest.raises(ArchiveUnverifiableError, match="signature"):
        await export_attribution_archive(
            db_session,
            BATCH_ID,
            transport=httpx.MockTransport(tamper_readback),
        )


@pytest.mark.asyncio
async def test_archive_coverage_becomes_stale_after_a_new_signed_event(
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
):
    _configure_archive(monkeypatch)
    log = await _create_attributed_log(db_session)
    transport, _, _ = _archive_transport()
    archived = await export_attribution_archive(db_session, BATCH_ID, transport=transport)
    assert archived.status == "CURRENT"

    log.human_action = "DENIED"
    await append_actor_attribution(
        db_session,
        log=log,
        action="DENIED",
        actor_id="test:admin",
        acted_at=datetime(2026, 11, 29, 13, 0, tzinfo=UTC),
        idempotency_key=stable_idempotency_key("deny", {"reconciliation_log_id": log.id}),
    )
    await db_session.flush()

    coverage = await verify_external_archive_coverage(db_session, BATCH_ID, transport=transport)
    assert coverage.status == "STALE"
    assert coverage.deletion_protection_verified is False


@pytest.mark.asyncio
async def test_archive_key_rotation_verifies_old_snapshot_without_resigning(
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
):
    _configure_archive(monkeypatch)
    await _create_attributed_log(db_session)
    transport, stored, requests = _archive_transport()
    original = await export_attribution_archive(db_session, BATCH_ID, transport=transport)

    next_key = "next-archive-signing-material-000000000001"
    monkeypatch.setattr(settings, "ATTRIBUTION_ARCHIVE_SIGNING_KEY_ID", "archive-next")
    monkeypatch.setattr(
        settings,
        "ATTRIBUTION_ARCHIVE_SIGNING_KEYRING_JSON",
        {"archive-test": ARCHIVE_KEY, "archive-next": next_key},
    )
    rotated_export = await export_attribution_archive(db_session, BATCH_ID, transport=transport)
    coverage = await verify_external_archive_coverage(db_session, BATCH_ID, transport=transport)

    assert coverage.status == "CURRENT"
    assert coverage.export_id == original.export_id
    assert rotated_export.export_id == original.export_id
    assert coverage.deletion_protection_verified is True
    assert len(stored) == 1
    assert len([request for request in requests if request.method == "POST"]) == 2

    monkeypatch.setattr(
        settings,
        "ATTRIBUTION_ARCHIVE_SIGNING_KEYRING_JSON",
        {"archive-next": next_key},
    )
    missing_historical_key = await verify_external_archive_coverage(db_session, BATCH_ID, transport=transport)
    assert missing_historical_key.status == "UNVERIFIABLE"
    assert missing_historical_key.deletion_protection_verified is False


@pytest.mark.asyncio
async def test_external_archive_detects_removal_of_the_entire_local_attribution_chain(
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
):
    _configure_archive(monkeypatch)
    log = await _create_attributed_log(db_session)
    transport, _, _ = _archive_transport()
    await export_attribution_archive(db_session, BATCH_ID, transport=transport)

    await db_session.execute(
        text("DELETE FROM reconciliation_actor_attributions WHERE reconciliation_log_id = :log_id"),
        {"log_id": log.id},
    )
    await db_session.execute(
        text("DELETE FROM reconciliation_attribution_checkpoints WHERE reconciliation_log_id = :log_id"),
        {"log_id": log.id},
    )
    await db_session.execute(
        text(
            "UPDATE reconciliation_logs "
            "SET human_action = NULL, actor_id = NULL, acted_at = NULL WHERE id = :log_id"
        ),
        {"log_id": log.id},
    )
    await db_session.commit()
    db_session.expire_all()

    coverage = await verify_external_archive_coverage(db_session, BATCH_ID, transport=transport)
    assert coverage.status == "TAMPERED"
    assert coverage.deletion_protection_verified is False


@pytest.mark.asyncio
async def test_missing_archive_configuration_is_explicit_and_unprotected(
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setattr(settings, "ATTRIBUTION_ARCHIVE_URL", "")
    coverage = await verify_external_archive_coverage(db_session, BATCH_ID)
    assert coverage.status == "UNCONFIGURED"
    assert coverage.deletion_protection_verified is False
    with pytest.raises(ArchiveNotConfiguredError):
        await export_attribution_archive(db_session, BATCH_ID)


@pytest.mark.parametrize("status_code", [302, 503])
@pytest.mark.asyncio
async def test_archive_redirect_or_unavailable_destination_never_claims_coverage(
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    status_code: int,
):
    _configure_archive(monkeypatch)

    def failing_destination(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status_code, headers={"Location": "https://unlisted.example.test"})

    coverage = await verify_external_archive_coverage(
        db_session,
        BATCH_ID,
        transport=httpx.MockTransport(failing_destination),
    )
    assert coverage.status == "UNAVAILABLE"
    assert coverage.deletion_protection_verified is False


@pytest.mark.asyncio
async def test_archive_api_requires_admin_and_local_verifier_reports_archive_separately(
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
):
    _configure_archive(monkeypatch)
    monkeypatch.setattr(settings, "ATTRIBUTION_ARCHIVE_URL", "")
    await _create_attributed_log(db_session)
    await db_session.commit()

    async with authenticated_client(
        transport=httpx.ASGITransport(app=app),
        base_url="http://test",
        role="READ_ONLY_AUDITOR",
    ) as auditor:
        denied = await auditor.post(f"/api/v1/reconciliation/{BATCH_ID}/attribution-archive")
        assert denied.status_code == 403

    async with authenticated_client(transport=httpx.ASGITransport(app=app), base_url="http://test") as admin:
        unavailable = await admin.post(f"/api/v1/reconciliation/{BATCH_ID}/attribution-archive")
        assert unavailable.status_code == 503
        verification = await admin.get(f"/api/v1/reconciliation/{BATCH_ID}/verify-audit-chain")

    data = verification.json()["data"]
    assert data["attribution"]["status"] == "VALID"
    assert data["external_archive"]["status"] == "UNCONFIGURED"
    assert data["external_archive"]["deletion_protection_verified"] is False
