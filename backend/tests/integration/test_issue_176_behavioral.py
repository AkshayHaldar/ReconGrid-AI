"""Behavioral coverage for bank-account scopes and Issue #176 invariants.

These tests are intentionally integration-level: they exercise the API and repository
contracts instead of asserting implementation strings.
"""

import asyncio
import io
from datetime import UTC, datetime
from decimal import Decimal

from httpx import ASGITransport, AsyncClient
from openpyxl import load_workbook
from sqlalchemy.ext.asyncio import AsyncSession

from app.main import app
from app.models.bank_account import BankAccount
from app.models.bank_transaction import BankTransaction
from app.models.reconciliation_log import ReconciliationLog
from app.models.reconciliation_log import ReconciliationBatch
from app.models.razorpay_settlement import RazorpaySettlement
from app.repositories.reconciliation_repo import ReconciliationRepository


async def test_account_creation_and_batch_ownership(db_session: AsyncSession):
    db_session.add(ReconciliationBatch(batch_id="kotak"))
    await db_session.commit()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post("/api/v1/bank/accounts", json={"name": "Treasury", "bank_name": "Kotak", "account_number_last4": "1234", "batch_id": "kotak"})
    assert response.status_code == 201
    assert response.json()["data"]["batch_id"] == "kotak"

    account = await db_session.get(BankAccount, response.json()["data"]["id"])
    assert account is not None and account.batch_id == "kotak"


async def test_upload_rejects_unknown_or_wrong_batch_account(db_session: AsyncSession):
    account = BankAccount(id="account-kotak", name="Kotak", bank_name="Kotak", account_number_last4="1234", batch_id="kotak")
    db_session.add(account)
    await db_session.commit()
    files = {"file": ("statement.csv", io.BytesIO(b"Date,Amount,Narration\n24/08/2026,10.00,Test\n"), "text/csv")}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        missing = await client.post("/api/v1/bank/upload", data={"batch_id": "kotak", "bank_account_id": "missing"}, files=files)
        wrong_batch = await client.post("/api/v1/bank/upload", data={"batch_id": "hdfc", "bank_account_id": account.id}, files=files)
    assert missing.status_code == 404
    assert wrong_batch.status_code == 403


async def test_account_creation_rejects_nonexistent_default_batch(db_session: AsyncSession):
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/api/v1/bank/accounts",
            json={"name": "Unowned", "bank_name": "Unknown", "account_number_last4": "9999", "batch_id": "default"},
        )
    assert response.status_code == 404


async def test_consolidated_records_filter_by_account(db_session: AsyncSession):
    accounts = [BankAccount(id=f"account-{name}", name=name, bank_name=name, account_number_last4="1234") for name in ("hdfc", "icici")]
    txs = [BankTransaction(id=f"tx-{name}", batch_id=name, bank_account_id=f"account-{name}", row_hash=f"hash-{name}", date=datetime.now(UTC), amount=Decimal("10.00"), direction="CREDIT", description=name) for name in ("hdfc", "icici")]
    logs = [ReconciliationLog(id=f"log-{name}", batch_id=name, bank_tx_id=f"tx-{name}", match_status="EXCEPTION", match_tier="TIER_3", diagnostic_type="UNRESOLVED", diagnostic_note=name) for name in ("hdfc", "icici")]
    db_session.add_all([*accounts, *txs, *logs])
    await db_session.commit()
    repo = ReconciliationRepository(db_session)
    rows, total = await repo.get_active_logs(batch_id="all", account_id="account-hdfc")
    assert total == 1 and rows[0].batch_id == "hdfc"


async def test_settlement_claims_are_excluded_across_batches(db_session: AsyncSession):
    settlement = RazorpaySettlement(id="settlement-176", settlement_id="rzp-176", amount=Decimal("10.00"), settlement_created_at=datetime.now(UTC))
    tx = BankTransaction(id="claim-tx", batch_id="hdfc", row_hash="claim-hash", date=datetime.now(UTC), amount=Decimal("10.00"), direction="CREDIT", description="claim")
    claim = ReconciliationLog(id="claim-log", batch_id="hdfc", bank_tx_id=tx.id, rzp_settlement_id=settlement.id, match_status="MATCHED", match_tier="TIER_1", diagnostic_type="EXACT_MATCH", diagnostic_note="claim")
    db_session.add_all([settlement, tx, claim])
    await db_session.commit()
    from app.repositories.settlement_repo import SettlementRepository
    assert await SettlementRepository(db_session).get_available_for_batch("icici") == []


async def test_concurrent_approvals_only_create_one_successor(db_session: AsyncSession):
    tx = BankTransaction(id="concurrent-tx", batch_id="concurrent", row_hash="concurrent-hash", date=datetime.now(UTC), amount=Decimal("10.00"), direction="CREDIT", description="concurrent")
    log = ReconciliationLog(id="concurrent-log", batch_id="concurrent", bank_tx_id=tx.id, match_status="SUGGESTED", match_tier="TIER_1", confidence_score=Decimal("0.99"), diagnostic_type="EXACT_MATCH", diagnostic_note="suggested")
    db_session.add_all([tx, log])
    await db_session.commit()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        responses = await asyncio.gather(*(client.post(f"/api/v1/reconciliation/records/{log.id}/approve", json={}) for _ in range(2)))
    assert sorted(response.status_code for response in responses) == [200, 409]


async def test_cross_batch_manual_approvals_cannot_claim_one_payout(db_session: AsyncSession):
    settlement = RazorpaySettlement(id="cross-manual-settlement", settlement_id="rzp-cross-manual", amount=Decimal("10.00"), settlement_created_at=datetime.now(UTC))
    transactions = [
        BankTransaction(id=f"cross-manual-tx-{batch}", batch_id=batch, row_hash=f"cross-manual-hash-{batch}", date=datetime.now(UTC), amount=Decimal("10.00"), direction="CREDIT", description=batch)
        for batch in ("cross-manual-a", "cross-manual-b")
    ]
    logs = [
        ReconciliationLog(id=f"cross-manual-log-{index}", batch_id=tx.batch_id, bank_tx_id=tx.id, rzp_settlement_id=settlement.id, match_status="SUGGESTED", match_tier="TIER_1", confidence_score=0.99, diagnostic_type="EXACT_MATCH", diagnostic_note=tx.batch_id)
        for index, tx in enumerate(transactions)
    ]
    db_session.add_all([settlement, *transactions, *logs])
    await db_session.commit()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        responses = await asyncio.gather(*(client.post(f"/api/v1/reconciliation/records/{log.id}/approve", json={}) for log in logs))
    assert sorted(response.status_code for response in responses) == [200, 409]


async def test_cross_batch_batch_approval_cannot_claim_one_payout(db_session: AsyncSession):
    settlement = RazorpaySettlement(id="cross-batch-settlement", settlement_id="rzp-cross-batch", amount=Decimal("10.00"), settlement_created_at=datetime.now(UTC))
    transactions = [
        BankTransaction(id=f"cross-batch-tx-{batch}", batch_id=batch, row_hash=f"cross-batch-hash-{batch}", date=datetime.now(UTC), amount=Decimal("10.00"), direction="CREDIT", description=batch)
        for batch in ("cross-batch-a", "cross-batch-b")
    ]
    logs = [
        ReconciliationLog(id=f"cross-batch-log-{index}", batch_id=tx.batch_id, bank_tx_id=tx.id, rzp_settlement_id=settlement.id, match_status="SUGGESTED", match_tier="TIER_1", confidence_score=0.99, diagnostic_type="EXACT_MATCH", diagnostic_note=tx.batch_id)
        for index, tx in enumerate(transactions)
    ]
    db_session.add_all([ReconciliationBatch(batch_id="cross-batch-a"), ReconciliationBatch(batch_id="cross-batch-b"), settlement, *transactions, *logs])
    await db_session.commit()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        responses = await asyncio.gather(*(client.post(f"/api/v1/reconciliation/{batch}/batch-approve", json={"min_confidence": 0.9}) for batch in ("cross-batch-a", "cross-batch-b")))
    assert sorted(response.status_code for response in responses) == [200, 200]
    assert sum(response.json()["data"]["approved_count"] for response in responses) == 1


async def test_cross_batch_conflict_resolution_cannot_claim_one_payout(db_session: AsyncSession):
    settlement = RazorpaySettlement(id="cross-conflict-settlement", settlement_id="rzp-cross-conflict", amount=Decimal("10.00"), settlement_created_at=datetime.now(UTC))
    transactions = [
        BankTransaction(id=f"cross-conflict-tx-{batch}", batch_id=batch, row_hash=f"cross-conflict-hash-{batch}", date=datetime.now(UTC), amount=Decimal("10.00"), direction="CREDIT", description=batch)
        for batch in ("cross-conflict-a", "cross-conflict-b")
    ]
    logs = [
        ReconciliationLog(id=f"cross-conflict-log-{index}", batch_id=tx.batch_id, bank_tx_id=tx.id, rzp_settlement_id=settlement.id, match_status="CONFLICT", match_tier="MANUAL", diagnostic_type="UNRESOLVED", diagnostic_note=tx.batch_id)
        for index, tx in enumerate(transactions)
    ]
    db_session.add_all([settlement, *transactions, *logs])
    await db_session.commit()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        responses = await asyncio.gather(*(client.post(f"/api/v1/reconciliation/records/{log.id}/resolve-conflict", json={"chosen_settlement_id": settlement.settlement_id}) for log in logs))
    assert sorted(response.status_code for response in responses) == [200, 409]


async def test_consolidated_audit_reads_keep_batch_chains_separate(db_session: AsyncSession):
    accounts = [
        BankAccount(id=f"audit-account-{name}", name=f"Audit {name}", bank_name=name, account_number_last4="1234", batch_id=name)
        for name in ("audit-a", "audit-b")
    ]
    transactions = [
        BankTransaction(
            id=f"audit-tx-{name}", batch_id=name, bank_account_id=f"audit-account-{name}",
            row_hash=f"audit-hash-{name}", date=datetime.now(UTC), amount=Decimal("10.00"),
            direction="CREDIT", description=name,
        )
        for name in ("audit-a", "audit-b")
    ]
    logs = [
        ReconciliationLog(
            id=f"audit-log-{name}", batch_id=name, bank_tx_id=f"audit-tx-{name}",
            match_status="EXCEPTION", match_tier="TIER_3", diagnostic_type="UNRESOLVED", diagnostic_note=name,
        )
        for name in ("audit-a", "audit-b")
    ]
    db_session.add_all([*accounts, *transactions, *logs])
    await db_session.commit()
    repo = ReconciliationRepository(db_session)
    a_rows = [row[0] async for row in repo.stream_chain_rows("audit-a")]
    b_rows = [row[0] async for row in repo.stream_chain_rows("audit-b")]
    assert a_rows and b_rows and set(a_rows).isdisjoint(b_rows)
    all_rows, total = await repo.get_active_logs("all", account_id="audit-account-a")
    assert total == 1 and all_rows[0].batch_id == "audit-a"


async def test_account_filtered_exports_contain_only_selected_account(db_session: AsyncSession):
    account_a = BankAccount(id="export-account-a", name="Export A", bank_name="A", account_number_last4="1111", batch_id="export-a")
    account_b = BankAccount(id="export-account-b", name="Export B", bank_name="B", account_number_last4="2222", batch_id="export-b")
    tx_a = BankTransaction(id="export-tx-a", batch_id="export-a", bank_account_id=account_a.id, row_hash="export-hash-a", date=datetime.now(UTC), amount=Decimal("10.00"), direction="CREDIT", description="ONLY_A")
    tx_b = BankTransaction(id="export-tx-b", batch_id="export-b", bank_account_id=account_b.id, row_hash="export-hash-b", date=datetime.now(UTC), amount=Decimal("20.00"), direction="CREDIT", description="ONLY_B")
    logs = [
        ReconciliationLog(id="export-log-a", batch_id="export-a", bank_tx_id=tx_a.id, match_status="EXCEPTION", match_tier="TIER_3", diagnostic_type="UNRESOLVED", diagnostic_note="A"),
        ReconciliationLog(id="export-log-b", batch_id="export-b", bank_tx_id=tx_b.id, match_status="EXCEPTION", match_tier="TIER_3", diagnostic_type="UNRESOLVED", diagnostic_note="B"),
    ]
    db_session.add_all([account_a, account_b, tx_a, tx_b, *logs])
    await db_session.commit()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        csv = await client.get("/api/v1/reconciliation/all/export?account_id=export-account-a")
        xlsx = await client.get("/api/v1/reconciliation/all/export-xlsx?account_id=export-account-a")
        tally = await client.get("/api/v1/reconciliation/all/export-tally-xml?account_id=export-account-a")
    assert "ONLY_A" in csv.text and "ONLY_B" not in csv.text
    workbook = load_workbook(io.BytesIO(xlsx.content), read_only=True, data_only=True)
    workbook_text = " ".join(str(value) for sheet in workbook.worksheets for row in sheet.iter_rows() for value in row)
    assert xlsx.status_code == 200 and "ONLY_A" in workbook_text and "ONLY_B" not in workbook_text
    assert tally.status_code == 200 and "ONLY_B" not in tally.text

