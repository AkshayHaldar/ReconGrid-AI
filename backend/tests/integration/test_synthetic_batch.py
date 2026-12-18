"""Integration test running the full reconciliation pipeline on the 50+ golden synthetic dataset."""

import json
import random
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.bank_transaction import BankTransaction
from app.models.razorpay_settlement import RazorpaySettlement
from app.repositories.reconciliation_repo import ReconciliationRepository
from app.services import reconciliation
from app.services.reconciliation import ReconciliationEngine
from app.utils.money import calculate_standard_fees, to_decimal


@pytest.mark.asyncio
async def test_golden_synthetic_batch(db_session: AsyncSession):
    fixture_path = Path(__file__).parent.parent / "fixtures" / "synthetic_batch.json"
    assert fixture_path.exists(), "synthetic_batch.json fixture must exist"

    with open(fixture_path, "r", encoding="utf-8") as f:
        fixture_data = json.load(f)

    now = datetime.now(UTC)
    recon_repo = ReconciliationRepository(db_session)
    engine = ReconciliationEngine(recon_repo)

    # 1. Ingest settlements
    saved_settlements = []
    for s in fixture_data["settlements"]:
        dt = now - timedelta(days=s.get("days_ago", 1))
        setl = RazorpaySettlement(
            settlement_id=s["settlement_id"],
            amount=to_decimal(s["amount"]),
            gross_amount=to_decimal(s["gross_amount"]),
            fees=to_decimal(s["fees"]),
            tax=to_decimal(s["tax"]),
            utr=s.get("utr"),
            status=s.get("status", "processed"),
            settlement_created_at=dt,
            raw_payload=s.get("payload", {}),
            is_test_mode=True,
        )
        db_session.add(setl)
        saved_settlements.append(setl)

    # Add extra settlements to ensure scale >= 50 using standard fee calculations
    for i in range(12, 55):
        amt = Decimal(f"{(i * 3500) % 80000 + 10000}.00")
        fees, tax, net_amt = calculate_standard_fees(amt)
        setl = RazorpaySettlement(
            settlement_id=f"setl_gold_{i:03d}",
            amount=net_amt,
            gross_amount=amt,
            fees=fees,
            tax=tax,
            utr=f"CMS0029384918{i:02d}",
            status="processed",
            settlement_created_at=now - timedelta(days=i % 10),
            raw_payload={},
            is_test_mode=True,
        )
        db_session.add(setl)
        saved_settlements.append(setl)

    await db_session.flush()

    # 2. Ingest bank transactions
    saved_bank_txs = []
    for idx, b in enumerate(fixture_data["bank_transactions"]):
        dt = now - timedelta(days=b.get("days_ago", 1))
        tx = BankTransaction(
            date=dt,
            amount=to_decimal(b["amount"]),
            direction=b.get("direction", "CREDIT"),
            utr=b.get("utr"),
            description=b["description"],
            row_hash=f"hash_test_gold_{idx}",
            raw_csv_row=b,
            batch_id="golden_batch",
        )
        db_session.add(tx)
        saved_bank_txs.append(tx)

    # Add matching bank transactions for extra settlements
    for i in range(12, 55):
        target_s = saved_settlements[i - 1]
        tx = BankTransaction(
            date=target_s.settlement_created_at,
            amount=to_decimal(target_s.amount),
            direction="CREDIT",
            utr=target_s.utr,
            description=f"CMS/{target_s.utr}/HDFC/RAZORPAY PAYOUT {i}",
            row_hash=f"hash_test_gold_{i:03d}",
            raw_csv_row={},
            batch_id="golden_batch",
        )
        db_session.add(tx)
        saved_bank_txs.append(tx)

    await db_session.flush()

    # 3. Run reconciliation engine
    reconciled_logs = await engine.reconcile_batch(
        bank_transactions=saved_bank_txs,
        settlements=saved_settlements,
        batch_id="golden_batch",
    )

    summary = await recon_repo.get_summary_metrics("golden_batch")

    # 4. Assertions on success metrics
    assert summary["total_records"] >= 50, f"Expected >= 50 records, got {summary['total_records']}"
    assert summary["match_rate_percentage"] >= 85.0, (
        f"Expected match rate >= 85%, got {summary['match_rate_percentage']}%"
    )
    assert summary["matched_count"] > 0
    assert summary["suggested_count"] > 0, "Suggested matches must be identified"
    assert summary["conflict_count"] > 0, "Conflicts must be detected"
    assert summary["exception_count"] > 0, "Exceptions must be caught and preserved"
    assert summary["total_reconciled_amount"] > Decimal("0.00")
    assert summary["total_ingested_amount"] > summary["total_reconciled_amount"]

    # Verify that exceptions have honest, non-empty reason notes
    for log in reconciled_logs:
        if log.match_status == "EXCEPTION":
            assert len(log.diagnostic_note) > 5
            assert log.diagnostic_type == "UNRESOLVED"


# --- Indexed matching must give exactly what the old full scans gave ---------------------------------------------


class _ScanIndex(reconciliation._SettlementIndex):
    """The pre-index behaviour: every lookup scans all settlements in input order."""

    def __init__(self, entries):
        super().__init__(entries)
        self._entries = list(entries)

    def within(self, tx_ts, seconds):
        return [e for e in self._entries if abs(tx_ts - e.ts) <= seconds]

    def with_shared_token(self, tokens, tx_ts, seconds):
        return [e for e in self._entries if abs(tx_ts - e.ts) <= seconds and tokens & e.desc_tokens]

    def first_utr_substring_match(self, search_utrs):
        for s_utr, s_norm, candidates in self._utr_rows:
            for su in search_utrs:
                if (su in s_utr) or (s_utr in su) or (s_norm and su in s_norm) or (s_norm and s_norm in su):
                    return s_utr, s_norm, candidates
        return None


_WORDS = ["ACME", "GLOBAL", "TRADERS", "PAYOUT", "RAZORPAY", "SETTLEMENT", "NORTH", "SOUTH", "MART", "LABS"]


def _random_dataset(seed: int, size: int = 90):
    """Settlements and bank rows with many timestamp, amount and UTR collisions, to exercise every tie-break."""
    rng = random.Random(seed)
    base = datetime(2026, 10, 1, 6, tzinfo=UTC)
    amounts = [Decimal(a) for a in ("1500.00", "2400.00", "5000.00", "7300.00", "12000.00", "18250.00")]
    settlements = []
    for i in range(size):
        gross = rng.choice(amounts)
        fees, tax, net = calculate_standard_fees(gross)
        utr = rng.choice([f"CMS{rng.randrange(10**9, 10**10)}", f"UTR{i:04d}ABCD", "AB12", f"HDFC{i:07d}", ""])
        settlements.append(
            {
                "settlement_id": f"setl_eq_{i:03d}",
                "amount": net,
                "gross_amount": gross,
                "fees": fees,
                "tax": tax,
                "utr": utr or None,
                "at": base + timedelta(hours=6 * rng.randrange(0, 70)),
                "description": f"{rng.choice(_WORDS)} {rng.choice(_WORDS)} {rng.randrange(0, 12)}",
            }
        )
    bank = []
    for i in range(size * 2):
        src = rng.choice(settlements)
        kind = rng.choice(["exact", "padded", "inside", "desc", "date", "batch", "stray"])
        at = src["at"] + timedelta(hours=rng.randrange(-100, 100))
        utr, amount, desc = None, src["amount"], f"MISC {rng.choice(_WORDS)} {rng.randrange(0, 12)}"
        if kind == "exact":
            utr, at = src["utr"], src["at"]
        elif kind == "padded" and src["utr"]:
            utr = f"NEFT-{src['utr']}-X"
        elif kind == "inside" and src["utr"] and len(src["utr"]) > 8:
            utr = src["utr"][2:-1]
        elif kind == "desc":
            desc = src["description"] + " CR"
        elif kind == "date":
            amount = src["gross_amount"]
        elif kind == "batch":
            other = rng.choice(settlements)
            amount = src["amount"] + other["amount"]
            at = src["at"]
        else:
            amount = Decimal(rng.randrange(100, 90000)) + Decimal("0.37")
            utr = rng.choice([None, "XYZ", "QQQQQQQQ"])
        bank.append({"date": at, "amount": amount, "utr": utr, "description": desc})
    return settlements, bank


async def _run_dataset(db_session, tag: str, settlements, bank):
    setl_rows = [
        RazorpaySettlement(
            settlement_id=f"{s['settlement_id']}_{tag}",
            amount=s["amount"],
            gross_amount=s["gross_amount"],
            fees=s["fees"],
            tax=s["tax"],
            utr=s["utr"],
            status="processed",
            settlement_created_at=s["at"],
            raw_payload={"description": s["description"]},
            is_test_mode=True,
        )
        for s in settlements
    ]
    bank_rows = [
        BankTransaction(
            date=b["date"],
            amount=b["amount"],
            direction="CREDIT",
            utr=b["utr"],
            description=b["description"],
            row_hash=f"hash_eq_{tag}_{i:04d}",
            raw_csv_row={},
            batch_id=f"eq_{tag}",
        )
        for i, b in enumerate(bank)
    ]
    db_session.add_all(setl_rows + bank_rows)
    await db_session.flush()
    engine = ReconciliationEngine(ReconciliationRepository(db_session))
    logs = await engine.reconcile_batch(bank_rows, setl_rows, batch_id=f"eq_{tag}")
    by_bank_id = {log.bank_tx_id: log for log in logs}
    suffix = f"_{tag}"
    out = []
    for row in bank_rows:
        log = by_bank_id[row.id]
        setl = next((s for s in setl_rows if s.id == log.rzp_settlement_id), None)
        note = log.diagnostic_note.replace(suffix, "")
        out.append(
            (
                log.match_status,
                log.match_tier,
                log.confidence_score,
                log.delta_amount,
                log.diagnostic_type,
                note,
                setl.settlement_id.removesuffix(suffix) if setl else None,
            )
        )
    return out


@pytest.mark.parametrize("seed", [1, 2, 3])
@pytest.mark.asyncio
async def test_indexed_matching_equals_full_scans(db_session: AsyncSession, monkeypatch, seed: int):
    settlements, bank = _random_dataset(seed)

    indexed = await _run_dataset(db_session, f"idx{seed}", settlements, bank)
    monkeypatch.setattr(reconciliation, "_SettlementIndex", _ScanIndex)
    scanned = await _run_dataset(db_session, f"scan{seed}", settlements, bank)

    assert indexed == scanned
    tiers = {(row[1], row[4]) for row in indexed}
    # The dataset must actually reach every indexed tier, otherwise the comparison proves nothing.
    assert ("TIER_1", "EXACT_MATCH") in tiers
    assert ("TIER_2", "FUZZY_MATCH") in tiers
    assert ("TIER_0", "DATE_AMOUNT_FALLBACK") in tiers
    assert ("TIER_3", "BATCHED_SETTLEMENT") in tiers
    assert any(row[0] == "SUGGESTED" and row[1] == "TIER_1" for row in indexed)  # Tier 1.5


def _entries(specs):
    return [reconciliation._SettlementEntry(spec, pos) for pos, spec in enumerate(specs)]


def _fake_settlement(i: int, utr: str | None, at: datetime, desc: str):
    return RazorpaySettlement(
        settlement_id=f"setl_idx_{i}",
        amount=Decimal("100.00"),
        gross_amount=Decimal("120.00"),
        utr=utr,
        settlement_created_at=at,
        raw_payload={"description": desc},
    )


def test_index_window_includes_both_edges_and_nothing_beyond():
    t0 = datetime(2026, 10, 10, tzinfo=UTC)
    day = timedelta(days=1)
    entries = _entries(
        [
            _fake_settlement(i, None, t0 + offset, "X")
            for i, offset in enumerate([-4 * day, -3 * day, 0 * day, 3 * day, 4 * day])
        ]
    )
    index = reconciliation._SettlementIndex(entries)
    got = index.within(t0.timestamp(), 3 * 86400)
    assert sorted(e.pos for e in got) == [1, 2, 3]
    assert [e.pos for e in index.within(t0.timestamp() + 10 * 86400, 3 * 86400)] == []


def test_index_utr_match_follows_input_order_and_short_references():
    at = datetime(2026, 10, 10, tzinfo=UTC)
    entries = _entries(
        [
            _fake_settlement(0, "AB12", at, "A"),  # shorter than 6: only a scan can find it
            _fake_settlement(1, "CMS1234567890", at, "B"),
            _fake_settlement(2, "UTR9999999999", at, "C"),
        ]
    )
    index = reconciliation._SettlementIndex(entries)
    scan = _ScanIndex(entries)
    for search in (
        ["1234567890"],
        ["NEFTCMS1234567890X"],
        ["XAB12X00"],
        ["9999999999"],
        ["NOTTHERE1"],
        ["CMS1234567890", "1234567890"],
    ):
        assert index.first_utr_substring_match(search) == scan.first_utr_substring_match(search)
    assert index.first_utr_substring_match(["1234567890"])[0] == "CMS1234567890"
    assert index.first_utr_substring_match(["NOTTHERE1"]) is None
    assert index.first_utr_substring_match(["ZZAB12ZZ"])[0] == "AB12"
