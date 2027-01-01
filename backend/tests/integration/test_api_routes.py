"""Integration tests for all REST API endpoints: bank, razorpay, reconciliation, qa, and demo."""

import asyncio
import io
from datetime import UTC, datetime
from decimal import Decimal

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.rate_limit import rate_limiter
from app.main import app
from app.models.bank_transaction import BankTransaction
from app.models.razorpay_settlement import RazorpaySettlement
from app.models.reconciliation_log import ReconciliationLog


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

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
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

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        result = await client.post(f"/api/v1/reconciliation/records/{denied.id}/revert", json={})
    assert result.status_code == 409
    await db_session.refresh(denied)
    await db_session.refresh(claimant)
    assert not denied.superseded and denied.human_action == "DENIED"
    assert not claimant.superseded and claimant.match_status == active_claim


@pytest.mark.asyncio
async def test_bank_upload_and_transactions_flow(db_session: AsyncSession):
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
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
    async with AsyncClient(transport=transport, base_url="http://test") as client:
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
    async with AsyncClient(transport=transport, base_url="http://test") as client:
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

        # 3. Actions on nonexistent records return 404.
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
    async with AsyncClient(transport=transport, base_url="http://test") as client:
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

        # 5. Check rec_b: it must be automatically transitioned to EXCEPTION (unlinked)
        resp_all = await client.get("/api/v1/reconciliation/conflict_test_batch/records?status=ALL")
        all_recs = resp_all.json()["data"]["records"]
        updated_b = next(r for r in all_recs if r["bank_tx_id"] == rec_b["bank_tx_id"])
        assert updated_b["id"] != rec_b["id"]
        assert updated_b["match_status"] == "EXCEPTION"
        assert updated_b["human_action"] == "AUTO_DISPLACED"
        assert updated_b["rzp_settlement_db_id"] is None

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
        original_a = await db_session.get(ReconciliationLog, rec_a["id"])
        original_b = await db_session.get(ReconciliationLog, rec_b["id"])
        assert original_a is not None and original_a.match_status == "CONFLICT"
        assert original_a.superseded_by_id == resolved_a["id"]
        assert original_b is not None and original_b.match_status == "CONFLICT"
        assert original_b.superseded_by_id == updated_b["id"]


@pytest.mark.asyncio
async def test_qa_and_demo_endpoints(db_session: AsyncSession):
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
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


# --- Rate limiting on the abuse-prone endpoints --------------------------------------------------------------


class _Clock:
    def __init__(self) -> None:
        self.now = 5000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def rate_clock(monkeypatch):
    clock = _Clock()
    monkeypatch.setattr(rate_limiter.memory, "_clock", clock)
    return clock


def _assert_rate_limited(resp, limit: int) -> None:
    assert resp.status_code == 429
    assert int(resp.headers["Retry-After"]) >= 1
    body = resp.json()
    assert body["success"] is False
    assert body["data"] is None
    assert body["error"]["code"] == "RATE_LIMITED"
    assert body["error"]["details"]["limit"] == limit
    assert body["error"]["details"]["retry_after_seconds"] == int(resp.headers["Retry-After"])


async def test_qa_ask_is_rate_limited_and_recovers_after_the_window(monkeypatch, rate_clock):
    monkeypatch.setattr(settings, "RATE_LIMIT_QA_ASK", 2)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        payload = {"query": "What is the status of settlement setl_none?"}
        assert (await client.post("/api/v1/qa/ask", json=payload)).status_code == 200
        assert (await client.post("/api/v1/qa/ask", json=payload)).status_code == 200
        blocked = await client.post("/api/v1/qa/ask", json=payload)
        _assert_rate_limited(blocked, 2)
        # Other endpoints are not affected by the Q&A budget.
        assert (await client.get("/api/v1/qa/history")).status_code == 200

        rate_clock.now += settings.RATE_LIMIT_WINDOW_SECONDS
        assert (await client.post("/api/v1/qa/ask", json=payload)).status_code == 200


async def test_bank_upload_is_rate_limited(monkeypatch, rate_clock):
    monkeypatch.setattr(settings, "RATE_LIMIT_BANK_UPLOAD", 2)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        statuses = []
        for _ in range(2):
            resp = await client.post("/api/v1/bank/upload", files={"file": ("notes.txt", b"x", "text/plain")})
            statuses.append(resp.status_code)
        blocked = await client.post("/api/v1/bank/upload", files={"file": ("notes.txt", b"x", "text/plain")})

    assert statuses == [415, 415]  # reached the handler, then refused for the file type
    _assert_rate_limited(blocked, 2)


async def test_webhook_flood_is_stopped_before_signature_check_and_rejected_rows(monkeypatch, rate_clock):
    monkeypatch.setattr(settings, "RATE_LIMIT_WEBHOOK_RAZORPAY", 3)
    headers = {"X-Razorpay-Signature": "forged", "Content-Type": "application/json"}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        codes = [
            (await client.post("/api/v1/webhooks/razorpay", content=b"{}", headers=headers)).status_code
            for _ in range(3)
        ]
        blocked = await client.post("/api/v1/webhooks/razorpay", content=b"{}", headers=headers)

    assert codes == [400, 400, 400]
    _assert_rate_limited(blocked, 3)


async def test_limits_are_per_client_ip_and_proxy_header_is_opt_in(monkeypatch, rate_clock):
    monkeypatch.setattr(settings, "RATE_LIMIT_QA_ASK", 1)
    payload = {"query": "What is the status of settlement setl_none?"}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        assert (
            await client.post("/api/v1/qa/ask", json=payload, headers={"X-Forwarded-For": "203.0.113.1"})
        ).status_code == 200
        # Header ignored by default: same socket address, so the second caller shares the first one's budget.
        assert (
            await client.post("/api/v1/qa/ask", json=payload, headers={"X-Forwarded-For": "203.0.113.2"})
        ).status_code == 429

        rate_limiter.reset()
        monkeypatch.setattr(settings, "RATE_LIMIT_TRUST_PROXY_HEADERS", True)
        assert (
            await client.post("/api/v1/qa/ask", json=payload, headers={"X-Forwarded-For": "203.0.113.1"})
        ).status_code == 200
        assert (
            await client.post("/api/v1/qa/ask", json=payload, headers={"X-Forwarded-For": "203.0.113.2"})
        ).status_code == 200
        assert (
            await client.post("/api/v1/qa/ask", json=payload, headers={"X-Forwarded-For": "203.0.113.1"})
        ).status_code == 429


async def test_rate_limit_can_be_disabled(monkeypatch):
    monkeypatch.setattr(settings, "RATE_LIMIT_QA_ASK", 1)
    monkeypatch.setattr(settings, "RATE_LIMIT_ENABLED", False)
    payload = {"query": "What is the status of settlement setl_none?"}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        codes = [(await client.post("/api/v1/qa/ask", json=payload)).status_code for _ in range(3)]

    assert codes == [200, 200, 200]


async def test_zero_limit_disables_only_that_endpoint(monkeypatch):
    monkeypatch.setattr(settings, "RATE_LIMIT_QA_ASK", 0)
    payload = {"query": "What is the status of settlement setl_none?"}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        codes = [(await client.post("/api/v1/qa/ask", json=payload)).status_code for _ in range(3)]

    assert codes == [200, 200, 200]
