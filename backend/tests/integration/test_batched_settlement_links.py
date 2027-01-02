"""A Tier 3b match (one bank credit for 2 or 3 payouts) keeps every payout it covers.

Before the link table only the first payout was stored, so the others looked unclaimed on the next upload
and every statutory export counted the first payout alone.
"""

import io
import os
import sqlite3
import subprocess
import sys
import xml.etree.ElementTree as ET
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from httpx import ASGITransport, AsyncClient
from openpyxl import load_workbook
from sqlalchemy import select

from app.main import app
from app.models.bank_transaction import BankTransaction
from app.models.razorpay_settlement import RazorpaySettlement
from app.models.reconciliation_log import ReconciliationBatch
from app.models.reconciliation_log_settlement import ReconciliationLogSettlement
from app.repositories.reconciliation_repo import ReconciliationRepository
from app.repositories.settlement_repo import SettlementRepository
from app.services.reconciliation import ReconciliationEngine, verify_batch_audit_chain

NOW = datetime.now(UTC)
# (settlement_id, net, gross, fee, gst): net + fee + gst == gross, so a voucher balances only with every payout.
PAYOUTS = [
    ("setl_b1", "24100.00", "25000.00", "762.71", "137.29"),
    ("setl_b2", "48200.00", "50000.00", "1525.42", "274.58"),
    ("setl_b3", "12050.00", "12500.00", "381.36", "68.64"),
]


def _settlements(count: int) -> list[RazorpaySettlement]:
    return [
        RazorpaySettlement(
            settlement_id=setl_id,
            amount=Decimal(net),
            gross_amount=Decimal(gross),
            fees=Decimal(fee),
            tax=Decimal(gst),
            status="processed",
            settlement_created_at=NOW - timedelta(days=1),
            raw_payload={},
            is_test_mode=True,
        )
        for setl_id, net, gross, fee, gst in PAYOUTS[:count]
    ]


def _bank(batch_id: str, amount: str, key: str) -> BankTransaction:
    return BankTransaction(
        batch_id=batch_id,
        row_hash=f"{batch_id}-{key}",
        date=NOW,
        amount=Decimal(amount),
        direction="CREDIT",
        description=f"DIRECT CR {key}",
        utr=None,
    )


async def _batched_run(db_session, batch_id: str, count: int = 2):
    """One bank credit equal to the sum of the first `count` payouts, reconciled once."""
    settlements = _settlements(count)
    total = sum((Decimal(p[1]) for p in PAYOUTS[:count]), Decimal("0.00"))
    bank = _bank(batch_id, str(total), "batched")
    db_session.add_all([*settlements, bank])
    await db_session.commit()
    repo = ReconciliationRepository(db_session)
    logs = await ReconciliationEngine(repo).reconcile_batch([bank], settlements, batch_id=batch_id)
    await db_session.commit()
    return repo, settlements, bank, logs


async def _links(db_session, log_id: str) -> list[str]:
    rows = await db_session.scalars(
        select(RazorpaySettlement.settlement_id)
        .join(ReconciliationLogSettlement, ReconciliationLogSettlement.rzp_settlement_id == RazorpaySettlement.id)
        .where(ReconciliationLogSettlement.reconciliation_log_id == log_id)
        .order_by(ReconciliationLogSettlement.position)
    )
    return list(rows)


async def test_two_payout_match_stores_every_leg_and_keeps_the_first_as_primary(db_session):
    _, settlements, _, logs = await _batched_run(db_session, "bl-two")
    (log,) = logs
    assert (log.match_status, log.diagnostic_type) == ("MATCHED", "BATCHED_SETTLEMENT")
    assert log.rzp_settlement_id == settlements[0].id  # the smaller payout is the first leg
    legs = await _links(db_session, log.id)
    assert sorted(legs) == ["setl_b1", "setl_b2"]
    assert legs[0] == log.rzp_settlement.settlement_id


async def test_three_payout_match_stores_all_three_legs(db_session):
    _, _, _, logs = await _batched_run(db_session, "bl-three", count=3)
    (log,) = logs
    assert log.diagnostic_type == "BATCHED_SETTLEMENT"
    assert sorted(await _links(db_session, log.id)) == ["setl_b1", "setl_b2", "setl_b3"]


async def test_plain_match_has_no_link_rows(db_session):
    setl = _settlements(1)[0]
    bank = _bank("bl-plain", "24100.00", "plain")
    bank.utr = "PLAINUTR1"
    setl.utr = "PLAINUTR1"
    db_session.add_all([setl, bank])
    await db_session.commit()
    (log,) = await ReconciliationEngine(ReconciliationRepository(db_session)).reconcile_batch(
        [bank], [setl], batch_id="bl-plain"
    )
    await db_session.commit()
    assert log.match_status == "MATCHED"
    assert await _links(db_session, log.id) == []


async def test_second_payout_stays_claimed_on_the_next_incremental_upload(db_session):
    batch = "bl-claim"
    repo, settlements, _, (batched,) = await _batched_run(db_session, batch)
    # New credits for each payout alone. Before the link table the payout that was not stored looked free.
    late = [_bank(batch, "24100.00", "late1"), _bank(batch, "48200.00", "late2")]
    db_session.add_all(late)
    await db_session.commit()
    logs = await ReconciliationEngine(repo).reconcile_batch(late, settlements, batch_id=batch, incremental=True)
    await db_session.commit()
    assert len(logs) == 2
    assert all(log.match_status not in ("MATCHED", "SUGGESTED", "CONFLICT") for log in logs)
    assert all(log.rzp_settlement_id is None for log in logs)
    active = await repo.get_active_status_map(batch)
    assert active[batched.bank_tx_id] == "MATCHED"


async def test_audit_chain_is_verified_after_a_batched_run_and_a_human_decision(db_session):
    batch = "bl-chain"
    repo, _, _, (log,) = await _batched_run(db_session, batch)
    assert (await verify_batch_audit_chain(repo, batch)).status == "VERIFIED"

    (successor,) = await repo.append_decisions([(log, {"diagnostic_note": log.diagnostic_note + " [reviewed]"})])
    await db_session.commit()
    assert successor.id != log.id
    assert await _links(db_session, successor.id) == await _links(db_session, log.id)
    assert (await verify_batch_audit_chain(repo, batch)).status == "VERIFIED"


async def test_repointing_a_decision_drops_the_old_legs(db_session):
    repo, settlements, _, (log,) = await _batched_run(db_session, "bl-repoint")
    other = settlements[1] if log.rzp_settlement_id == settlements[0].id else settlements[0]
    (successor,) = await repo.append_decisions([(log, {"rzp_settlement_id": other.id})])
    await db_session.commit()
    assert await _links(db_session, successor.id) == []


async def test_records_endpoint_lists_every_settlement_id(db_session):
    await _batched_run(db_session, "bl-api")
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get("/api/v1/reconciliation/bl-api/records")
    (record,) = response.json()["data"]["records"]
    assert sorted(record["rzp_settlement_ids"]) == ["setl_b1", "setl_b2"]
    assert record["rzp_settlement_id"] == record["rzp_settlement_ids"][0]


async def test_tax_schedule_sums_every_payout(db_session):
    await _batched_run(db_session, "bl-tax")
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get("/api/v1/reconciliation/bl-tax/tax-schedule")
    data = response.json()["data"]
    assert data["settlement_count"] == 2
    assert Decimal(data["gross_volume"]) == Decimal("75000.00")
    assert Decimal(data["mdr_fees"]) == Decimal("2288.13")
    assert Decimal(data["gst_on_fees"]) == Decimal("411.87")
    assert Decimal(data["expected_tds"]) == Decimal("750.00")


async def test_tally_export_posts_one_balanced_voucher_for_a_batched_credit(db_session):
    await _batched_run(db_session, "bl-tally")
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get("/api/v1/reconciliation/bl-tally/export-tally-xml")
    assert response.headers["X-Skipped-Vouchers"] == "0"
    vouchers = ET.fromstring(response.text).findall(".//VOUCHER")
    assert len(vouchers) == 1
    amounts = [Decimal(entry.findtext("AMOUNT")) for entry in vouchers[0].findall("ALLLEDGERENTRIES.LIST")]
    assert sum(amounts) == Decimal("0.00")
    assert max(amounts) == Decimal("75000.00")
    narration = vouchers[0].findtext("NARRATION")
    assert "setl_b1" in narration and "setl_b2" in narration


async def test_xlsx_export_shows_the_combined_payout_figures(db_session):
    await _batched_run(db_session, "bl-xlsx")
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get("/api/v1/reconciliation/bl-xlsx/export-xlsx")
    sheet = load_workbook(io.BytesIO(response.content))["Reconciled Ledger"]
    row = [cell.value for cell in sheet[2]]
    assert sorted(row[2].split(" + ")) == ["setl_b1", "setl_b2"]
    assert [Decimal(str(v)) for v in row[3:8]] == [
        Decimal("72300.00"),
        Decimal("75000.00"),
        Decimal("2288.13"),
        Decimal("411.87"),
        Decimal("72300.00"),
    ]


async def test_a_signed_off_batch_freezes_the_other_payouts_too(db_session):
    _, settlements, _, (log,) = await _batched_run(db_session, "bl-freeze")
    db_session.add(ReconciliationBatch(batch_id="bl-freeze", is_locked=True))
    await db_session.commit()
    other = settlements[1] if log.rzp_settlement_id == settlements[0].id else settlements[0]
    changed, inserted = await SettlementRepository(db_session).upsert_settlement(
        {"settlement_id": other.settlement_id, "amount": Decimal("1.00")}
    )
    assert inserted is None
    assert changed.amount != Decimal("1.00")


def test_alembic_0005_backfills_batched_logs_from_the_note_and_downgrades(tmp_path):
    backend_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
    db_file = tmp_path / "migrate_links.db"
    env = {**os.environ, "DATABASE_URL": f"sqlite+aiosqlite:///{db_file}"}

    def alembic(*args):
        subprocess.run(
            [sys.executable, "-m", "alembic", *args], cwd=backend_dir, env=env, check=True, capture_output=True
        )

    alembic("upgrade", "0004_razorpay_adjustments")
    stamp = "2026-12-01 00:00:00"
    with sqlite3.connect(db_file) as conn:
        for key, setl in (("r1", "setl_x1"), ("r2", "setl_x2"), ("r3", "setl_x3")):
            conn.execute(
                "INSERT INTO razorpay_settlements (id, settlement_id, amount, gross_amount, fees, tax, status, "
                "settlement_created_at, raw_payload, is_test_mode, created_at, updated_at) "
                f"VALUES ('{key}', '{setl}', 10, 10, 0, 0, 'processed', '{stamp}', '{{}}', 1, '{stamp}', '{stamp}')"
            )
        conn.execute(
            "INSERT INTO bank_transactions (id, batch_id, row_hash, date, amount, direction, description, "
            "raw_csv_row, created_at, updated_at) "
            f"VALUES ('t1', 'b', 'h1', '{stamp}', 20, 'CREDIT', 'd', '{{}}', '{stamp}', '{stamp}')"
        )
        note = "Batched Settlement Match: Bank credit of Rs 20 matches 2 batched Razorpay payouts: setl_x1 (Rs 10) + setl_x2 (Rs 10)."
        for log_id, setl_pk, diag, text in (
            ("l1", "r1", "BATCHED_SETTLEMENT", note),
            ("l2", "r3", "BATCHED_SETTLEMENT", note),  # note does not start with the stored payout
            ("l3", "r1", "EXACT_MATCH", "plain"),
        ):
            conn.execute(
                "INSERT INTO reconciliation_logs (id, batch_id, bank_tx_id, rzp_settlement_id, match_status, "
                "match_tier, delta_amount, diagnostic_type, diagnostic_note, matched_at, superseded, entry_hash, "
                "created_at, updated_at) "
                f"VALUES ('{log_id}', 'b', 't1', '{setl_pk}', 'MATCHED', 'TIER_3', 0, '{diag}', '{text}', "
                f"'{stamp}', 0, 'x', '{stamp}', '{stamp}')"
            )
    alembic("upgrade", "head")
    with sqlite3.connect(db_file) as conn:
        links = conn.execute(
            "SELECT reconciliation_log_id, rzp_settlement_id, position FROM reconciliation_log_settlements "
            "ORDER BY reconciliation_log_id, position"
        ).fetchall()
    assert links == [("l1", "r1", 0), ("l1", "r2", 1), ("l2", "r3", 0)]
    alembic("downgrade", "0004_razorpay_adjustments")
    with sqlite3.connect(db_file) as conn:
        assert conn.execute("PRAGMA table_info(reconciliation_log_settlements)").fetchall() == []


async def test_waterfall_counts_every_payout_and_its_cards_list_the_batched_row(db_session):
    await _batched_run(db_session, "bl-wf")
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        waterfall = (await client.get("/api/v1/reconciliation/bl-wf/waterfall")).json()["data"]
        card = await client.get("/api/v1/reconciliation/bl-wf/records?waterfall_stage=MDR_FEE")
    assert waterfall["settlement_count"] == 2
    assert Decimal(waterfall["gross_volume"]) == Decimal("75000.00")
    assert Decimal(waterfall["net_bank_inflow"]) == Decimal("72300.00")
    assert waterfall["stage_counts"]["mdr_fees"] == 1
    assert len(card.json()["data"]["records"]) == 1
