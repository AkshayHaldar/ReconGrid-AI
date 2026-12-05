"""The Q&A agent only reads the bank batch it was asked about."""

from datetime import UTC, datetime
from decimal import Decimal

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.main import app
from app.models.bank_transaction import BankTransaction
from app.models.razorpay_settlement import RazorpaySettlement
from app.models.reconciliation_log import ReconciliationLog
from app.repositories.qa_repo import QaRepository

# batch -> (UTR, settlement ID, amounts of its matched rows)
BATCHES = {
    "hdfc": ("HDFC00998877", "setl_hdfcOnly01", ["1111.00"]),
    "icici": ("ICIC00112233", "setl_iciciOnly01", ["2222.00", "3333.00"]),
}


@pytest.fixture(autouse=True)
def no_llm(monkeypatch):
    monkeypatch.setattr(settings, "LLM_API_KEY", "")


@pytest.fixture
async def records(db_session: AsyncSession) -> dict[str, str]:
    """One matched ledger per batch; returns the first record id of each."""
    now = datetime.now(UTC)
    first: dict[str, str] = {}
    for batch_id, (utr, settlement_id, amounts) in BATCHES.items():
        settlement = RazorpaySettlement(
            settlement_id=settlement_id,
            amount=Decimal(amounts[0]),
            utr=utr,
            settlement_created_at=now,
            raw_payload={},
        )
        db_session.add(settlement)
        await db_session.flush()
        for number, amount in enumerate(amounts):
            bank = BankTransaction(
                batch_id=batch_id,
                row_hash=f"{batch_id}-{number}",
                date=now,
                amount=Decimal(amount),
                direction="CREDIT",
                utr=utr if number == 0 else f"{utr}{number}",
                description="RAZORPAY PAYOUT",
                raw_csv_row={},
            )
            db_session.add(bank)
            await db_session.flush()
            log = ReconciliationLog(
                batch_id=batch_id,
                bank_tx_id=bank.id,
                rzp_settlement_id=settlement.id,
                match_status="MATCHED",
                match_tier="TIER_1",
                diagnostic_type="EXACT_MATCH",
                diagnostic_note="Exact match.",
            )
            db_session.add(log)
            await db_session.flush()
            first.setdefault(batch_id, log.id)
    await db_session.commit()
    return first


async def ask(query: str, **body) -> dict:
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post("/api/v1/qa/ask", json={"query": query, **body})
    assert response.status_code == 200, response.text
    return response.json()["data"]


@pytest.mark.parametrize(("batch_id", "total", "amount"), [("hdfc", 1, "1111.00"), ("icici", 2, "5555.00")])
async def test_summary_metrics_come_from_the_requested_batch(records, batch_id, total, amount):
    summary = (await ask("Show me the batch summary", batch_id=batch_id))["retrieved_data"]["summary"]
    assert (summary["batch_id"], summary["total_records"]) == (batch_id, total)
    assert Decimal(str(summary["total_ingested_amount"])) == Decimal(amount)

    overview = (await ask("What is my match rate?", batch_id=batch_id))["retrieved_data"]["summary"]
    assert (overview["batch_id"], overview["matched_count"]) == (batch_id, total)


async def test_batch_id_defaults_to_the_default_batch(records):
    summary = (await ask("What is my match rate?"))["retrieved_data"]["summary"]
    assert (summary["batch_id"], summary["total_records"]) == ("default", 0)
    assert (await ask(f"Explain UTR {BATCHES['hdfc'][0]}"))["source_record_id"] is None


@pytest.mark.parametrize("term_index", [0, 1], ids=["utr", "settlement-id"])
@pytest.mark.parametrize(("own", "other"), [("hdfc", "icici"), ("icici", "hdfc")])
async def test_references_resolve_only_inside_their_batch(records, own, other, term_index):
    term = BATCHES[own][term_index]
    found = await ask(f"Explain {term}", batch_id=own)
    assert found["source_record_id"] == records[own]

    hidden = await ask(f"Explain {term}", batch_id=other)
    assert hidden["source_record_id"] is None
    assert hidden["source_settlement_id"] is None
    assert hidden["answer"].startswith("No record found")


async def test_context_record_and_history_from_another_batch_are_ignored(records):
    follow_up = "and what happens next?"
    history = [{"role": "user", "content": f"Explain UTR {BATCHES['icici'][0]}"}]

    same = await ask(follow_up, batch_id="icici", context_record_id=records["icici"])
    assert same["source_record_id"] == records["icici"]
    assert (await ask(follow_up, batch_id="icici", history=history))["source_record_id"] == records["icici"]

    for memory in ({"context_record_id": records["icici"]}, {"history": history}):
        assert (await ask(follow_up, batch_id="hdfc", **memory))["source_record_id"] is None, memory


async def test_repository_lookup_is_scoped(records, db_session: AsyncSession):
    repo = QaRepository(db_session)
    utr = BATCHES["hdfc"][0]
    assert (await repo.find_reconciliation_record(utr, "hdfc")).id == records["hdfc"]
    assert await repo.find_reconciliation_record(utr, "icici") is None
    assert await repo.find_reconciliation_record(utr) is None
    assert await repo.get_record_by_id(records["hdfc"], "icici") is None
