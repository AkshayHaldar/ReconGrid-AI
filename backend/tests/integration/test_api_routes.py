"""Integration tests for all REST API endpoints: bank, razorpay, reconciliation, qa, and demo."""

import asyncio
import io
from datetime import UTC, datetime
from decimal import Decimal

import pytest
from httpx import ASGITransport
from sqlalchemy import Engine, event, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.attribution import append_actor_attribution, stable_idempotency_key
from app.core.config import settings
from app.main import app
from app.models.bank_transaction import BankTransaction
from app.models.razorpay_settlement import RazorpaySettlement
from app.models.reconciliation_actor_attribution import (
    ReconciliationActorAttribution,
    ReconciliationAttributionCheckpoint,
)
from app.models.reconciliation_log import ReconciliationLog
from tests.api_client import authenticated_client


async def test_single_human_decisions_append_history_and_undo_the_active_successor(db_session: AsyncSession):
    bank = BankTransaction(
        id="audit-bank",
        batch_id="audit",
        row_hash="audit-human-actions",
        date=datetime(2026, 11, 26, tzinfo=UTC),
        amount=Decimal("100.00"),
        direction="CREDIT",
        description="Audit fixture",
    )
    original = ReconciliationLog(
        id="audit-original",
        bank_tx_id=bank.id,
        batch_id="audit",
        match_status="SUGGESTED",
        match_tier="TIER_2",
        confidence_score=0.95,
        diagnostic_type="FUZZY_MATCH",
        diagnostic_note="Initial suggestion",
    )
    db_session.add_all((bank, original))
    await db_session.commit()
    route = "/api/v1/reconciliation/records"

    async with authenticated_client(transport=ASGITransport(app=app), base_url="http://test") as client:
        approvals = await asyncio.gather(
            *(client.post(f"{route}/{original.id}/approve", json={"note": "Reviewed"}) for _ in range(2))
        )
        assert sorted(response.status_code for response in approvals) == [200, 409]
        response = next(response for response in approvals if response.status_code == 200)
        approved = response.json()["data"]
        assert approved["id"] != original.id
        assert approved["match_status"] == "MATCHED"
        assert (await client.post(f"{route}/{original.id}/deny", json={})).status_code == 409

        response = await client.post(f"{route}/{approved['id']}/revert", json={})
        assert response.status_code == 200
        suggested = response.json()["data"]
        assert suggested["match_status"] == "SUGGESTED"
        assert suggested["id"] != approved["id"]

        response = await client.post(f"{route}/{suggested['id']}/deny", json={})
        assert response.status_code == 200
        denied = response.json()["data"]
        assert denied["match_status"] == "EXCEPTION"
        assert denied["id"] != suggested["id"]
        response = await client.post(f"{route}/{denied['id']}/revert", json={})
        assert response.status_code == 200
        reverted_denial = response.json()["data"]
        assert reverted_denial["match_status"] == "SUGGESTED" and reverted_denial["human_action"] is None
        assert (await client.post(f"{route}/{reverted_denial['id']}/revert", json={})).status_code == 409
        assert (
            await client.post(
                f"{route}/{reverted_denial['id']}/resolve-conflict", json={"chosen_settlement_id": "DISMISS"}
            )
        ).status_code == 409

    await db_session.refresh(original)
    assert original.superseded and original.superseded_by_id == approved["id"]
    assert original.match_status == "SUGGESTED" and original.diagnostic_note == "Initial suggestion"
    approval = await db_session.get(ReconciliationLog, approved["id"])
    assert approval is not None and approval.superseded and approval.superseded_by_id == suggested["id"]
    assert approval.match_status == "MATCHED" and approval.human_action == "APPROVED"


@pytest.mark.asyncio
async def test_stale_idempotency_replay_does_not_hide_reapproval_after_revert(db_session: AsyncSession):
    bank = BankTransaction(
        id="idempotency-bank",
        batch_id="idempotency-replay",
        row_hash="idempotency-replay-bank",
        date=datetime(2026, 11, 26, tzinfo=UTC),
        amount=Decimal("100.00"),
        direction="CREDIT",
        description="Idempotency replay fixture",
    )
    original = ReconciliationLog(
        id="idempotency-original",
        bank_tx_id=bank.id,
        batch_id="idempotency-replay",
        match_status="SUGGESTED",
        match_tier="TIER_2",
        confidence_score=0.95,
        diagnostic_type="FUZZY_MATCH",
        diagnostic_note="Initial suggestion",
    )
    db_session.add_all((bank, original))
    await db_session.commit()
    route = "/api/v1/reconciliation/records"
    headers = {"Idempotency-Key": "repeat-approval"}

    async with authenticated_client(transport=ASGITransport(app=app), base_url="http://test") as client:
        first = await client.post(f"{route}/{original.id}/approve", json={}, headers=headers)
        assert first.status_code == 200
        first_approval = first.json()["data"]
        replay = await client.post(f"{route}/{original.id}/approve", json={}, headers=headers)
        assert replay.status_code == 200
        assert replay.json()["data"]["id"] == first_approval["id"]

        reverted = await client.post(f"{route}/{first_approval['id']}/revert", json={})
        assert reverted.status_code == 200
        suggested = reverted.json()["data"]
        assert suggested["match_status"] == "SUGGESTED"

        stale_replay = await client.post(f"{route}/{original.id}/approve", json={}, headers=headers)
        assert stale_replay.status_code == 409
        reapproved = await client.post(f"{route}/{suggested['id']}/approve", json={}, headers=headers)
        assert reapproved.status_code == 200
        second_approval = reapproved.json()["data"]
        assert second_approval["id"] != first_approval["id"]
        assert second_approval["match_status"] == "MATCHED"

    active_suggestion = await db_session.get(ReconciliationLog, suggested["id"])
    assert active_suggestion is not None and active_suggestion.superseded
    actions = (
        await db_session.scalars(
            select(ReconciliationActorAttribution.action).where(
                ReconciliationActorAttribution.reconciliation_log_id.in_(
                    [first_approval["id"], suggested["id"], second_approval["id"]]
                )
            )
        )
    ).all()
    assert list(actions).count("APPROVED") == 2
    assert list(actions).count("REVERTED") == 1


@pytest.mark.asyncio
async def test_demo_reset_removes_attribution_children_only_for_requested_batch(
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
):
    attribution_key = "demo-reset-attribution-key-material-00000001"
    monkeypatch.setattr(settings, "ATTRIBUTION_SIGNING_KEY_ID", "demo-reset-key")
    monkeypatch.setattr(settings, "ATTRIBUTION_SIGNING_KEYRING_JSON", {"demo-reset-key": attribution_key})

    logs = []
    for suffix, batch_id in (("target", "demo-reset-target"), ("other", "demo-reset-other")):
        bank = BankTransaction(
            id=f"demo-reset-bank-{suffix}",
            batch_id=batch_id,
            row_hash=f"demo-reset-row-{suffix}",
            date=datetime(2026, 11, 26, tzinfo=UTC),
            amount=Decimal("100.00"),
            direction="CREDIT",
            description="Demo reset fixture",
        )
        log = ReconciliationLog(
            id=f"demo-reset-log-{suffix}",
            bank_tx_id=bank.id,
            batch_id=batch_id,
            match_status="MATCHED",
            match_tier="TIER_2",
            human_action="APPROVED",
            diagnostic_type="FUZZY_MATCH",
            diagnostic_note="Demo reset fixture",
        )
        db_session.add_all((bank, log))
        await db_session.flush()
        await append_actor_attribution(
            db_session,
            log=log,
            action="APPROVED",
            actor_id="test:admin",
            acted_at=datetime(2026, 11, 26, 12, 0, tzinfo=UTC),
            idempotency_key=stable_idempotency_key("demo-reset", {"log_id": log.id}),
        )
        logs.append(log)
    await db_session.commit()
    target_id, other_id = logs[0].id, logs[1].id

    async with authenticated_client(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post("/api/v1/demo/reset?batch_id=demo-reset-target")
    assert response.status_code == 200

    db_session.expire_all()
    assert await db_session.get(ReconciliationLog, target_id) is None
    assert (
        await db_session.scalar(
            select(ReconciliationActorAttribution).where(
                ReconciliationActorAttribution.reconciliation_log_id == target_id
            )
        )
        is None
    )
    assert (
        await db_session.scalar(
            select(ReconciliationAttributionCheckpoint).where(
                ReconciliationAttributionCheckpoint.reconciliation_log_id == target_id
            )
        )
        is None
    )
    assert await db_session.get(ReconciliationLog, other_id) is not None
    assert (
        await db_session.scalar(
            select(ReconciliationAttributionCheckpoint).where(
                ReconciliationAttributionCheckpoint.reconciliation_log_id == other_id
            )
        )
        is not None
    )


@pytest.mark.asyncio
async def test_verify_audit_chain_batches_attribution_database_queries(
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
):
    batch_id = "verify-attribution-batch"
    monkeypatch.setattr(settings, "ATTRIBUTION_SIGNING_KEY_ID", "verify-batch-key")
    monkeypatch.setattr(
        settings,
        "ATTRIBUTION_SIGNING_KEYRING_JSON",
        {"verify-batch-key": "verify-attribution-key-material-000000001"},
    )
    for index in range(8):
        bank = BankTransaction(
            id=f"verify-batch-bank-{index}",
            batch_id=batch_id,
            row_hash=f"verify-batch-row-{index}",
            date=datetime(2026, 11, 26, tzinfo=UTC),
            amount=Decimal("100.00"),
            direction="CREDIT",
            description="Audit verification fixture",
        )
        log = ReconciliationLog(
            id=f"verify-batch-log-{index}",
            bank_tx_id=bank.id,
            batch_id=batch_id,
            match_status="MATCHED",
            match_tier="TIER_2",
            human_action="APPROVED",
            diagnostic_type="FUZZY_MATCH",
            diagnostic_note="Audit verification fixture",
        )
        db_session.add_all((bank, log))
        await db_session.flush()
        await append_actor_attribution(
            db_session,
            log=log,
            action="APPROVED",
            actor_id="test:admin",
            acted_at=datetime(2026, 11, 26, 12, 0, tzinfo=UTC),
            idempotency_key=stable_idempotency_key("verify-batch", {"log_id": log.id}),
        )
    await db_session.commit()

    statements: list[str] = []

    def capture_statement(connection, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    event.listen(Engine, "before_cursor_execute", capture_statement)
    try:
        async with authenticated_client(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.get(f"/api/v1/reconciliation/{batch_id}/verify-audit-chain")
    finally:
        event.remove(Engine, "before_cursor_execute", capture_statement)

    assert response.status_code == 200
    data = response.json()["data"]
    assert data["attribution"]["status"] == "VALID"
    assert len(data["attribution"]["statuses"]) == 8
    assert sum("reconciliation_actor_attributions" in query.lower() for query in statements) == 1
    assert sum("reconciliation_attribution_checkpoints" in query.lower() for query in statements) == 1


@pytest.mark.parametrize("active_claim", ["MATCHED", "SUGGESTED"])
async def test_reverting_denial_preserves_another_active_settlement_claim(db_session: AsyncSession, active_claim: str):
    now = datetime.now(UTC)
    settlement = RazorpaySettlement(
        id="claimed-settlement",
        settlement_id="setl_active_claim",
        amount=Decimal("100.00"),
        settlement_created_at=now,
    )
    denied_tx = BankTransaction(
        id="denied-tx",
        batch_id="revert-claim",
        row_hash="denied-tx",
        date=now,
        amount=Decimal("100.00"),
        direction="CREDIT",
        description="Denied transaction",
    )
    claimant_tx = BankTransaction(
        id="claimant-tx",
        batch_id="revert-claim",
        row_hash="claimant-tx",
        date=now,
        amount=Decimal("100.00"),
        direction="CREDIT",
        description="Claimant transaction",
    )
    denied = ReconciliationLog(
        id="denied-log",
        batch_id="revert-claim",
        bank_tx_id=denied_tx.id,
        rzp_settlement_id=settlement.id,
        match_status="EXCEPTION",
        human_action="DENIED",
        match_tier="TIER_2",
        diagnostic_type="UNRESOLVED",
        diagnostic_note="Suggestion denied",
    )
    claimant = ReconciliationLog(
        id="claimant-log",
        batch_id="revert-claim",
        bank_tx_id=claimant_tx.id,
        rzp_settlement_id=settlement.id,
        match_status=active_claim,
        match_tier="TIER_2",
        diagnostic_type="FUZZY_MATCH",
        diagnostic_note="Active claim",
    )
    db_session.add_all((settlement, denied_tx, claimant_tx, denied, claimant))
    await db_session.commit()

    async with authenticated_client(transport=ASGITransport(app=app), base_url="http://test") as client:
        result = await client.post(f"/api/v1/reconciliation/records/{denied.id}/revert", json={})
    assert result.status_code == 409
    await db_session.refresh(denied)
    await db_session.refresh(claimant)
    assert not denied.superseded and denied.human_action == "DENIED"
    assert not claimant.superseded and claimant.match_status == active_claim


@pytest.mark.asyncio
async def test_bank_upload_and_transactions_flow(db_session: AsyncSession):
    transport = ASGITransport(app=app)
    async with authenticated_client(transport=transport, base_url="http://test") as client:
        # 1. Upload sample CSV
        csv_content = (
            "Date,Chq/Ref No.,Narration,Deposit Amt.,Withdrawal Amt.\n"
            "24/08/2026,CMS002938491805,CMS/CMS002938491805/RAZORPAY ORDER 4521,49100.00,0.00\n"
        )
        files = {"file": ("statement.csv", io.BytesIO(csv_content.encode("utf-8")), "text/csv")}
        resp = await client.post("/api/v1/bank/upload", data={"batch_id": "api_test_batch"}, files=files)
        assert resp.status_code == 200
        data = resp.json()
        assert data["success"] is True
        assert data["data"]["inserted_count"] == 1

        # 2. Get bank transactions
        tx_resp = await client.get("/api/v1/bank/transactions?batch_id=api_test_batch")
        assert tx_resp.status_code == 200
        tx_data = tx_resp.json()
        assert tx_data["success"] is True
        assert len(tx_data["data"]) == 1
        assert tx_data["data"][0]["amount"] == "49100.00"


@pytest.mark.asyncio
async def test_razorpay_sync_and_list_endpoints(db_session: AsyncSession):
    transport = ASGITransport(app=app)
    async with authenticated_client(transport=transport, base_url="http://test") as client:
        # 1. Sync settlements
        sync_resp = await client.post(
            "/api/v1/razorpay/sync?batch_id=api_test_batch",
            json={"count": 10, "skip": 0, "force_resync": False},
        )
        assert sync_resp.status_code == 200
        data = sync_resp.json()
        assert data["success"] is True

        # 2. List settlements
        list_resp = await client.get("/api/v1/razorpay/settlements")
        assert list_resp.status_code == 200
        list_data = list_resp.json()
        assert list_data["success"] is True


@pytest.mark.asyncio
async def test_reconciliation_status_records_and_export(db_session: AsyncSession):
    transport = ASGITransport(app=app)
    async with authenticated_client(transport=transport, base_url="http://test") as client:
        # Seed test batch
        await client.post("/api/v1/demo/seed?count=15")

        # 1. Get batch status
        status_resp = await client.get("/api/v1/reconciliation/default/status")
        assert status_resp.status_code == 200
        status_data = status_resp.json()
        assert status_data["success"] is True
        assert status_data["data"]["total_records"] > 0

        # 2. Get records with search & filter
        records_resp = await client.get("/api/v1/reconciliation/default/records?status=ALL&q=4521&page=1&page_size=10")
        assert records_resp.status_code == 200
        records_data = records_resp.json()
        assert records_data["success"] is True
        records = records_data["data"]["records"]
        assert len(records) > 0

        now = datetime.now(UTC)
        action_bank = BankTransaction(
            id="api-human-action-bank",
            batch_id="api-human-actions",
            row_hash="api-human-action-bank",
            date=now,
            amount=Decimal("100.00"),
            direction="CREDIT",
            description="Human action fixture",
        )
        conflict_bank = BankTransaction(
            id="api-conflict-bank",
            batch_id="api-human-actions",
            row_hash="api-conflict-bank",
            date=now,
            amount=Decimal("100.00"),
            direction="CREDIT",
            description="Conflict fixture",
        )
        conflict_settlement = RazorpaySettlement(
            id="api-conflict-settlement",
            settlement_id="setl_api_conflict",
            amount=Decimal("100.00"),
            settlement_created_at=now,
        )
        suggested_log = ReconciliationLog(
            id="api-human-suggested",
            bank_tx_id=action_bank.id,
            batch_id="api-human-actions",
            match_status="SUGGESTED",
            match_tier="TIER_2",
            confidence_score=0.95,
            diagnostic_type="FUZZY_MATCH",
            diagnostic_note="Human action fixture",
        )
        conflict_log = ReconciliationLog(
            id="api-human-conflict",
            bank_tx_id=conflict_bank.id,
            batch_id="api-human-actions",
            rzp_settlement_id=conflict_settlement.id,
            match_status="CONFLICT",
            match_tier="TIER_2",
            confidence_score=0.80,
            diagnostic_type="UNRESOLVED",
            diagnostic_note="Conflict fixture",
        )
        db_session.add_all((action_bank, conflict_bank, conflict_settlement, suggested_log, conflict_log))
        await db_session.commit()

        # 3. Approve action & revert back to SUGGESTED
        appr_resp = await client.post(
            f"/api/v1/reconciliation/records/{suggested_log.id}/approve",
            json={"note": "Approved by auditor"},
        )
        assert appr_resp.status_code == 200
        assert appr_resp.json()["data"]["match_status"] == "MATCHED"
        approved_id = appr_resp.json()["data"]["id"]
        approved_log = await db_session.get(ReconciliationLog, approved_id)
        assert approved_log is not None
        await db_session.refresh(approved_log)
        assert approved_log.actor_id == "test:admin"
        assert approved_log.acted_at is not None
        await db_session.refresh(suggested_log)
        assert suggested_log.superseded and suggested_log.superseded_by_id == approved_id

        rev_appr_resp = await client.post(
            f"/api/v1/reconciliation/records/{approved_id}/revert",
            json={"note": "Undo approval"},
        )
        assert rev_appr_resp.status_code == 200
        assert rev_appr_resp.json()["data"]["match_status"] == "SUGGESTED"
        assert rev_appr_resp.json()["data"]["human_action"] is None
        reverted_id = rev_appr_resp.json()["data"]["id"]
        reverted_log = await db_session.get(ReconciliationLog, reverted_id)
        assert reverted_log is not None
        await db_session.refresh(reverted_log)
        assert reverted_log.actor_id == "test:admin"
        assert reverted_log.acted_at is not None
        assert reverted_log.human_action is None

        # 4. Deny action & revert back to SUGGESTED
        deny_resp = await client.post(
            f"/api/v1/reconciliation/records/{reverted_id}/deny",
            json={"note": "Rejected discrepancy"},
        )
        assert deny_resp.status_code == 200
        assert deny_resp.json()["data"]["match_status"] == "EXCEPTION"
        denied_id = deny_resp.json()["data"]["id"]
        denied_log = await db_session.get(ReconciliationLog, denied_id)
        assert denied_log is not None
        await db_session.refresh(denied_log)
        assert denied_log.actor_id == "test:admin"
        assert denied_log.acted_at is not None

        rev_deny_resp = await client.post(
            f"/api/v1/reconciliation/records/{denied_id}/revert",
            json={"note": "Undo denial"},
        )
        assert rev_deny_resp.status_code == 200
        assert rev_deny_resp.json()["data"]["match_status"] == "SUGGESTED"
        assert rev_deny_resp.json()["data"]["human_action"] is None
        reverted_denial_id = rev_deny_resp.json()["data"]["id"]

        # Reverting a record without APPROVED/DENIED human_action returns 409
        assert (
            await client.post(f"/api/v1/reconciliation/records/{reverted_denial_id}/revert", json={})
        ).status_code == 409

        # 5. Resolve conflict action
        resolve_resp = await client.post(
            f"/api/v1/reconciliation/records/{conflict_log.id}/resolve-conflict",
            json={"chosen_settlement_id": conflict_settlement.settlement_id, "note": "Resolved manual match"},
        )
        assert resolve_resp.status_code == 200
        assert resolve_resp.json()["data"]["match_status"] == "MATCHED"
        resolved_log = await db_session.get(ReconciliationLog, resolve_resp.json()["data"]["id"])
        assert resolved_log is not None and resolved_log.actor_id == "test:admin"
        assert resolved_log.acted_at is not None
        resolution_event = await db_session.scalar(
            select(ReconciliationActorAttribution).where(
                ReconciliationActorAttribution.reconciliation_log_id == resolved_log.id
            )
        )
        assert resolution_event is not None and resolution_event.action == "RESOLVED"

        # 6. Action on nonexistent record (404s)
        assert (
            await client.post("/api/v1/reconciliation/records/nonexistent/approve", json={"note": "Test"})
        ).status_code == 404
        assert (
            await client.post("/api/v1/reconciliation/records/nonexistent/deny", json={"note": "Test"})
        ).status_code == 404
        assert (
            await client.post("/api/v1/reconciliation/records/nonexistent/revert", json={"note": "Test"})
        ).status_code == 404
        assert (
            await client.post(
                "/api/v1/reconciliation/records/nonexistent/resolve-conflict", json={"chosen_settlement_id": "s1"}
            )
        ).status_code == 404

        # 4. Export CSV.
        export_resp = await client.get("/api/v1/reconciliation/default/export")
        assert export_resp.status_code == 200
        assert "text/csv" in export_resp.headers.get("content-type", "")
        assert "Date,Direction,Bank Description" in export_resp.text


@pytest.mark.asyncio
async def test_conflict_locking_and_competing_resolution_flow(db_session: AsyncSession):
    transport = ASGITransport(app=app)
    async with authenticated_client(transport=transport, base_url="http://test") as client:
        # 1. Seed demo settlements first so settlements exist in DB
        await client.post("/api/v1/demo/seed?count=15")

        # 2. Upload CSV with 2 duplicate UTR entries claiming same settlement
        csv_content = (
            "Date,Chq/Ref No.,Narration,Deposit Amt.,Withdrawal Amt.\n"
            "24/08/2026,CMS002938491811,CMS/002938491811/BRANCH A,50000.00,0.00\n"
            "24/08/2026,CMS002938491811,CMS/002938491811/BRANCH B,50000.00,0.00\n"
        )
        files = {"file": ("statement.csv", io.BytesIO(csv_content.encode("utf-8")), "text/csv")}
        await client.post("/api/v1/bank/upload", data={"batch_id": "conflict_test_batch"}, files=files)

        # 3. Get records - verify both are in CONFLICT
        resp = await client.get("/api/v1/reconciliation/conflict_test_batch/records?status=CONFLICT")
        assert resp.status_code == 200
        conflicts = resp.json()["data"]["records"]
        assert len(conflicts) == 2
        rec_a, rec_b = conflicts[0], conflicts[1]
        assert rec_a["match_status"] == "CONFLICT"
        assert rec_b["match_status"] == "CONFLICT"
        target_setl_id = rec_a["rzp_settlement_id"]
        assert target_setl_id

        # 4. Resolve conflict on rec_a allocating the settlement
        res_resp = await client.post(
            f"/api/v1/reconciliation/records/{rec_a['id']}/resolve-conflict",
            json={"chosen_settlement_id": target_setl_id, "note": "Verified with branch A"},
        )
        assert res_resp.status_code == 200
        resolved_a = res_resp.json()["data"]
        assert resolved_a["match_status"] == "MATCHED"
        assert resolved_a["human_action"] == "RESOLVED"
        original_a = await db_session.get(ReconciliationLog, rec_a["id"])
        assert original_a is not None
        await db_session.refresh(original_a)
        assert original_a.match_status == "CONFLICT"
        assert original_a.superseded and original_a.superseded_by_id == resolved_a["id"]
        resolved_log = await db_session.get(ReconciliationLog, resolved_a["id"])
        assert resolved_log is not None
        await db_session.refresh(resolved_log)
        assert resolved_log.actor_id == "test:admin"
        assert resolved_log.acted_at is not None
        resolution_event = await db_session.scalar(
            select(ReconciliationActorAttribution).where(
                ReconciliationActorAttribution.reconciliation_log_id == resolved_log.id
            )
        )
        assert resolution_event is not None and resolution_event.action == "RESOLVED"

        # 5. Check rec_b: it must be automatically transitioned to EXCEPTION (unlinked)
        resp_all = await client.get("/api/v1/reconciliation/conflict_test_batch/records?status=ALL")
        all_recs = resp_all.json()["data"]["records"]
        updated_b = next(r for r in all_recs if r["bank_tx_id"] == rec_b["bank_tx_id"])
        assert updated_b["id"] != rec_b["id"]
        assert updated_b["match_status"] == "EXCEPTION"
        assert updated_b["human_action"] == "AUTO_DISPLACED"
        assert updated_b["rzp_settlement_db_id"] is None
        original_b = await db_session.get(ReconciliationLog, rec_b["id"])
        assert original_b is not None
        await db_session.refresh(original_b)
        assert original_b.match_status == "CONFLICT"
        assert original_b.superseded and original_b.superseded_by_id == updated_b["id"]
        displaced_log = await db_session.get(ReconciliationLog, updated_b["id"])
        assert displaced_log is not None
        await db_session.refresh(displaced_log)
        assert displaced_log.actor_id == "test:admin"
        assert displaced_log.acted_at is not None
        displacement_event = await db_session.scalar(
            select(ReconciliationActorAttribution).where(
                ReconciliationActorAttribution.reconciliation_log_id == displaced_log.id
            )
        )
        assert displacement_event is not None and displacement_event.action == "AUTO_DISPLACED"

        # 6. Test dismissing a conflict as EXCEPTION
        dismiss_csv = (
            "Date,Chq/Ref No.,Narration,Deposit Amt.,Withdrawal Amt.\n"
            "24/08/2026,CMS002938491811,CMS/002938491811/DISMISS A,50000.00,0.00\n"
            "24/08/2026,CMS002938491811,CMS/002938491811/DISMISS B,50000.00,0.00\n"
        )
        files2 = {"file": ("statement.csv", io.BytesIO(dismiss_csv.encode("utf-8")), "text/csv")}
        await client.post("/api/v1/bank/upload", data={"batch_id": "dismiss_batch"}, files=files2)
        recs_resp = await client.get("/api/v1/reconciliation/dismiss_batch/records?status=CONFLICT")
        dismiss_target = recs_resp.json()["data"]["records"][0]

        dis_resp = await client.post(
            f"/api/v1/reconciliation/records/{dismiss_target['id']}/resolve-conflict",
            json={"chosen_settlement_id": "DISMISS", "note": "Unlink completely"},
        )
        assert dis_resp.status_code == 200
        assert dis_resp.json()["data"]["match_status"] == "EXCEPTION"
        assert dis_resp.json()["data"]["human_action"] == "DISMISSED"
        assert dis_resp.json()["data"]["rzp_settlement_db_id"] is None
        dismissed_id = dis_resp.json()["data"]["id"]
        original_dismissed = await db_session.get(ReconciliationLog, dismiss_target["id"])
        assert original_dismissed is not None
        await db_session.refresh(original_dismissed)
        assert original_dismissed.match_status == "CONFLICT"
        assert original_dismissed.superseded and original_dismissed.superseded_by_id == dismissed_id
        dismissed_log = await db_session.get(ReconciliationLog, dismissed_id)
        assert dismissed_log is not None
        await db_session.refresh(dismissed_log)
        assert dismissed_log.actor_id == "test:admin"
        assert dismissed_log.acted_at is not None


@pytest.mark.asyncio
async def test_qa_and_demo_endpoints(db_session: AsyncSession):
    transport = ASGITransport(app=app)
    async with authenticated_client(transport=transport, base_url="http://test") as client:
        # Seed batch first
        await client.post("/api/v1/demo/seed?count=15")

        # 1. Ask question
        ask_resp = await client.post(
            "/api/v1/qa/ask",
            json={"query": "Why was order #4521 short?"},
        )
        assert ask_resp.status_code == 200
        assert ask_resp.json()["success"] is True

        # 2. Get QA history
        hist_resp = await client.get("/api/v1/qa/history")
        assert hist_resp.status_code == 200
        hist_data = hist_resp.json()
        assert hist_data["success"] is True
        assert len(hist_data["data"]) >= 1

        # 3. Sample statements (HDFC, ICICI, SBI)
        sample_hdfc = await client.get("/api/v1/demo/sample-statement?bank=HDFC")
        assert sample_hdfc.status_code == 200
        assert "text/csv" in sample_hdfc.headers.get("content-type", "")

        sample_icici = await client.get("/api/v1/demo/sample-statement?bank=ICICI")
        assert sample_icici.status_code == 200

        sample_sbi = await client.get("/api/v1/demo/sample-statement?bank=SBI")
        assert sample_sbi.status_code == 200
