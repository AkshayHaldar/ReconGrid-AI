"""SQL-aggregate summary/scorecard metrics must equal the old load-every-row maths, and the run time is measured."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import event, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.models.bank_transaction import BankTransaction
from app.models.batch_run_metric import BatchRunMetric
from app.models.razorpay_settlement import RazorpaySettlement
from app.models.reconciliation_log import ReconciliationLog
from app.repositories.reconciliation_repo import ReconciliationRepository
from app.schemas.reconciliation import ScorecardResponse
from app.services.reconciliation import ReconciliationEngine
from app.utils.money import to_decimal

BATCH = "agg_batch"
NOW = datetime(2026, 12, 1, 9, 30, tzinfo=UTC)

# (status, tier, human_action, direction, amount): cents on purpose, so a float SUM would drift.
ROWS = [
    ("MATCHED", "TIER_1", None, "CREDIT", "10000.10"),
    ("MATCHED", "TIER_1", None, "CREDIT", "20000.20"),
    ("MATCHED", "TIER_2", None, "CREDIT", "0.07"),
    ("SUGGESTED", "TIER_0", None, "CREDIT", "333.33"),
    ("SUGGESTED", "TIER_0", "APPROVED", "CREDIT", "444.44"),
    ("SUGGESTED", "TIER_0", "DENIED", "CREDIT", "1.01"),
    ("CONFLICT", "TIER_3", None, "CREDIT", "555.55"),
    ("CONFLICT", "TIER_3", "RESOLVED", "CREDIT", "666.66"),
    ("EXCEPTION", "TIER_3", None, "CREDIT", "7500.07"),
    ("EXCEPTION", "TIER_3", None, "DEBIT", "1250.50"),
    ("PENDING_SETTLEMENT_DATA", "TIER_0", None, "CREDIT", "3500.35"),
    ("MATCHED", "TIER_1", None, "DEBIT", "99.99"),
    ("MATCHED", "TIER_1", None, "debit", "0.01"),
]


async def _seed(session: AsyncSession, batch_id: str = BATCH) -> None:
    repo = ReconciliationRepository(session)
    for index, (status, tier, action, direction, amount) in enumerate(ROWS):
        bank = BankTransaction(
            date=NOW - timedelta(days=index),
            amount=Decimal(amount),
            direction=direction,
            utr=f"UTR{index:04d}",
            description=f"synthetic row {index}",
            row_hash=f"agg-{batch_id}-{index}",
            batch_id=batch_id,
            raw_csv_row={"payload": "x" * 50},
        )
        session.add(bank)
        await session.flush()
        log = await repo.add_log(
            {
                "batch_id": batch_id,
                "bank_tx_id": bank.id,
                "match_status": status,
                "match_tier": tier,
                "confidence_score": 1.0,
                "delta_amount": Decimal("0.00"),
                "diagnostic_type": "UNRESOLVED" if status == "EXCEPTION" else "EXACT_MATCH",
                "diagnostic_note": f"note {index}",
                "matched_at": NOW + timedelta(minutes=index),
                "human_action": action,
            }
        )
        if index == 5:  # a superseded log must not be counted
            await repo.add_log(
                {
                    "batch_id": batch_id,
                    "bank_tx_id": bank.id,
                    "match_status": "EXCEPTION",
                    "match_tier": "TIER_3",
                    "delta_amount": Decimal("0.00"),
                    "matched_at": NOW,
                    "superseded": True,
                }
            )
        assert log.id
    await session.commit()


async def _legacy_metrics(session: AsyncSession, batch_id: str) -> dict:
    """The previous implementation: every active log, bank row and settlement loaded, summed in Python."""
    stmt = (
        select(ReconciliationLog)
        .options(selectinload(ReconciliationLog.bank_transaction), selectinload(ReconciliationLog.rzp_settlement))
        .where(ReconciliationLog.batch_id == batch_id, ReconciliationLog.superseded == False)
    )
    logs = (await session.execute(stmt)).scalars().all()
    zero = Decimal("0.00")
    out = {
        "total": len(logs),
        "credit": zero,
        "debit": zero,
        "tiers": {},
        "counts": {},
        "amounts": {},
        "last": None,
        "exceptions": [],
    }
    for log in logs:
        bank = log.bank_transaction
        amount = to_decimal(bank.amount)
        if bank.direction.upper() == "DEBIT":
            out["debit"] += amount
        else:
            out["credit"] += amount
        status = log.match_status
        if (
            status == "MATCHED"
            or (status == "SUGGESTED" and log.human_action == "APPROVED")
            or (status == "CONFLICT" and log.human_action == "RESOLVED")
        ):
            status = "matched"
        out["counts"][status] = out["counts"].get(status, 0) + 1
        out["amounts"][status] = out["amounts"].get(status, zero) + amount
        out["tiers"][log.match_tier] = out["tiers"].get(log.match_tier, 0) + 1
        naive = log.matched_at.replace(tzinfo=None)
        if out["last"] is None or naive > out["last"]:
            out["last"] = naive
        if status == "EXCEPTION":
            out["exceptions"].append((log.bank_tx_id, amount, bank.utr, bank.description, log.diagnostic_note))
    return out


@pytest.mark.asyncio
async def test_summary_and_scorecard_match_the_previous_python_totals(db_session: AsyncSession):
    await _seed(db_session)
    legacy = await _legacy_metrics(db_session, BATCH)
    repo = ReconciliationRepository(db_session)

    summary = await repo.get_summary_metrics(BATCH)
    card = await repo.get_scorecard_metrics(BATCH)

    zero = Decimal("0.00")
    counts, amounts = legacy["counts"], legacy["amounts"]
    assert summary["total_records"] == card["total_rows_processed"] == legacy["total"] == len(ROWS)
    assert summary["matched_count"] == card["total_matched_count"] == counts["matched"] == 7
    assert summary["suggested_count"] == counts["SUGGESTED"] == 2
    assert summary["conflict_count"] == counts["CONFLICT"] == 1
    assert summary["exception_count"] == counts["EXCEPTION"] == 2
    assert summary["pending_count"] == counts["PENDING_SETTLEMENT_DATA"] == 1
    assert summary["total_credit_amount"] == card["total_credit_amount"] == legacy["credit"]
    assert summary["total_debit_amount"] == card["total_debit_amount"] == legacy["debit"]
    assert summary["total_ingested_amount"] == card["total_ingested_amount"] == legacy["credit"] + legacy["debit"]
    assert summary["net_ingested_amount"] == legacy["credit"] - legacy["debit"]
    assert summary["total_reconciled_amount"] == card["total_reconciled_amount"] == amounts["matched"]
    assert summary["total_exception_amount"] == card["total_exception_amount"] == amounts["EXCEPTION"]
    assert summary["total_pending_amount"] == card["total_pending_amount"] == amounts["PENDING_SETTLEMENT_DATA"]
    assert summary["total_suggested_amount"] == card["total_suggested_amount"] == amounts.get("SUGGESTED", zero)
    assert summary["total_conflict_amount"] == card["total_conflict_amount"] == amounts.get("CONFLICT", zero)
    assert summary["is_in_balance"] is False
    assert summary["match_rate_percentage"] == round(7 / len(ROWS) * 100.0, 2)
    assert summary["last_reconciled_at"].replace(tzinfo=None) == legacy["last"]
    for tier in ("TIER_0", "TIER_1", "TIER_2", "TIER_3"):
        assert card[f"{tier.lower()}_count"] == legacy["tiers"][tier]
    assert card["records_accounted_for"] == len(ROWS)
    assert card["is_fully_accounted"] is True

    # Money stays exact: 10000.10 + 20000.20 + 0.07 + 444.44 + 666.66 + 99.99 + 0.01 does not drift.
    assert amounts["matched"] == Decimal("31211.47")
    for key in ("total_ingested_amount", "total_reconciled_amount", "total_exception_amount", "net_ingested_amount"):
        assert isinstance(card[key], Decimal) and card[key] == card[key].quantize(Decimal("0.01"))
    ScorecardResponse(**card)  # float-free schema validation

    exceptions = [
        (e["bank_transaction_id"], e["amount"], e["utr"], e["description"], e["diagnostic_note"])
        for e in card["exceptions"]
    ]
    assert exceptions == legacy["exceptions"]
    assert all(isinstance(e["amount"], Decimal) for e in card["exceptions"])


@pytest.mark.asyncio
async def test_metrics_of_an_empty_batch(db_session: AsyncSession):
    repo = ReconciliationRepository(db_session)
    summary = await repo.get_summary_metrics("nothing_here")
    card = await repo.get_scorecard_metrics("nothing_here")

    assert summary["total_records"] == 0 and summary["total_ingested_amount"] == Decimal("0.00")
    assert summary["last_reconciled_at"] is None and summary["is_in_balance"] is False
    assert card["total_rows_processed"] == 0 and card["exceptions"] == []
    assert card["total_matched_percentage"] == Decimal("0.00")


@pytest.mark.asyncio
async def test_other_batches_are_not_counted(db_session: AsyncSession):
    await _seed(db_session)
    await _seed(db_session, batch_id="other_batch")

    summary = await ReconciliationRepository(db_session).get_summary_metrics(BATCH)

    assert summary["total_records"] == len(ROWS)


@pytest.mark.asyncio
async def test_metrics_never_select_raw_payload_columns(db_session: AsyncSession):
    await _seed(db_session)
    statements: list[str] = []

    def capture(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    sync_engine = db_session.get_bind()
    event.listen(sync_engine, "before_cursor_execute", capture)
    try:
        repo = ReconciliationRepository(db_session)
        await repo.get_summary_metrics(BATCH)
        await repo.get_scorecard_metrics(BATCH)
    finally:
        event.remove(sync_engine, "before_cursor_execute", capture)

    selects = [s for s in statements if s.lstrip().upper().startswith("SELECT")]
    assert selects, "the metrics queries did not run"
    assert not any("raw_csv_row" in s or "raw_payload" in s for s in selects)
    # One grouped query per call (+ one run-metric lookup + one exception list for the scorecard), never per row.
    assert len(selects) <= 5


def _settlement(settlement_id: str, utr: str, amount: str) -> RazorpaySettlement:
    return RazorpaySettlement(
        settlement_id=settlement_id,
        amount=Decimal(amount),
        gross_amount=Decimal(amount),
        fees=Decimal("0.00"),
        tax=Decimal("0.00"),
        utr=utr,
        status="processed",
        settlement_created_at=NOW,
        raw_payload={},
        is_test_mode=True,
    )


def _bank(index: int, utr: str, amount: str, batch_id: str) -> BankTransaction:
    return BankTransaction(
        date=NOW,
        amount=Decimal(amount),
        direction="CREDIT",
        utr=utr,
        description=f"CMS/{utr}/HDFC/PAYOUT",
        row_hash=f"run-{batch_id}-{index}",
        batch_id=batch_id,
    )


@pytest.mark.asyncio
async def test_scorecard_reports_the_measured_run_time(db_session: AsyncSession):
    repo = ReconciliationRepository(db_session)
    engine = ReconciliationEngine(repo)
    settlements = [_settlement("setl_rm_1", "CMSRM001", "500.00"), _settlement("setl_rm_2", "CMSRM002", "700.00")]
    banks = [_bank(1, "CMSRM001", "500.00", "run_batch"), _bank(2, "CMSRM002", "700.00", "run_batch")]
    db_session.add_all([*settlements, *banks])
    await db_session.flush()

    await engine.reconcile_batch(banks, settlements, batch_id="run_batch")
    await db_session.commit()

    metric = await repo.get_run_metric("run_batch")
    assert metric is not None and metric.rows_processed == 2
    assert metric.processing_time_seconds >= Decimal("0.0001")

    card = await repo.get_scorecard_metrics("run_batch")
    measured = Decimal(metric.processing_time_seconds).quantize(Decimal("0.0001"))
    assert card["processing_time_seconds"] == measured
    assert card["rows_per_second"] == (Decimal(2) / measured).quantize(Decimal("0.01"))


@pytest.mark.asyncio
async def test_a_second_run_overwrites_the_batch_run_metric(db_session: AsyncSession):
    repo = ReconciliationRepository(db_session)

    await repo.record_run_metric("one_row_per_batch", Decimal("1.2500"), 10)
    await repo.record_run_metric("one_row_per_batch", Decimal("0.5000"), 4)
    await db_session.commit()

    rows = (await db_session.execute(select(BatchRunMetric))).scalars().all()
    assert len(rows) == 1
    assert rows[0].processing_time_seconds == Decimal("0.5000") and rows[0].rows_processed == 4
    card = await repo.get_scorecard_metrics("one_row_per_batch")
    assert card["processing_time_seconds"] == Decimal("0.5000")
    assert card["rows_per_second"] == Decimal("8.00")  # the 4 rows of that run in 0.5 s


@pytest.mark.asyncio
async def test_scorecard_without_a_run_record_keeps_the_estimate_and_an_explicit_time_wins(db_session: AsyncSession):
    await _seed(db_session)
    repo = ReconciliationRepository(db_session)

    estimated = await repo.get_scorecard_metrics(BATCH)
    assert estimated["processing_time_seconds"] == (Decimal(len(ROWS)) * Decimal("0.00075")).quantize(Decimal("0.0001"))

    await repo.record_run_metric(BATCH, Decimal("2.0000"), len(ROWS))
    explicit = await repo.get_scorecard_metrics(BATCH, processing_time_seconds=Decimal("4.0000"))
    assert explicit["processing_time_seconds"] == Decimal("4.0000")
    assert explicit["rows_per_second"] == (Decimal(len(ROWS)) / Decimal(4)).quantize(Decimal("0.01"))


@pytest.mark.asyncio
async def test_scorecard_endpoint_returns_the_stored_run_time(db_session: AsyncSession):
    from httpx import ASGITransport, AsyncClient

    from app.main import app

    await _seed(db_session)
    await ReconciliationRepository(db_session).record_run_metric(BATCH, Decimal("3.2000"), len(ROWS))
    await db_session.commit()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.get(f"/api/v1/reconciliation/{BATCH}/scorecard")

    data = resp.json()["data"]
    assert resp.status_code == 200
    assert Decimal(str(data["processing_time_seconds"])) == Decimal("3.2")
    assert Decimal(str(data["rows_per_second"])) == (Decimal(len(ROWS)) / Decimal("3.2")).quantize(Decimal("0.01"))
