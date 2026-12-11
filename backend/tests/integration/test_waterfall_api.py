"""GET /reconciliation/{batch}/waterfall covers the whole batch and agrees with the tax schedule and scorecard."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from urllib.parse import urlencode

import pytest
from httpx import ASGITransport
from sqlalchemy.ext.asyncio import AsyncSession

from app.main import app
from app.models.bank_transaction import BankTransaction
from app.models.razorpay_settlement import RazorpayRefund, RazorpaySettlement
from app.models.reconciliation_log import ReconciliationLog
from tests.api_client import authenticated_client

START = datetime(2026, 1, 1, tzinfo=UTC)
DEDUCTIONS = ("mdr_fees", "gst_on_fees", "tds_194o", "refund_deductions")
AMOUNTS = ("gross_volume", *DEDUCTIONS, "expected_net_inflow", "net_bank_inflow", "variance", "unlinked_bank_inflow")
# Dashboard card id -> the stage count it shows.
STAGE_COUNTS = {
    "GROSS": "gross_volume",
    "MDR_FEE": "mdr_fees",
    "GST_TAX": "gst_on_fees",
    "TDS_194O": "tds_194o",
    "REFUNDS": "refund_deductions",
    "NET_CREDIT": "net_bank_inflow",
}


def _settlement(key: str, gross: str, net: str, fees: str = "0.00", tax: str = "0.00", **payload) -> RazorpaySettlement:
    return RazorpaySettlement(
        settlement_id=f"setl_{key}",
        gross_amount=Decimal(gross),
        amount=Decimal(net),
        fees=Decimal(fees),
        tax=Decimal(tax),
        raw_payload=payload,
    )


def _log(
    key: str,
    amount: str,
    settlement: RazorpaySettlement | None,
    *,
    batch: str = "wf",
    status: str = "MATCHED",
    direction: str = "CREDIT",
    day: int = 0,
    **fields,
) -> ReconciliationLog:
    return ReconciliationLog(
        batch_id=batch,
        bank_transaction=BankTransaction(
            batch_id=batch,
            row_hash=f"{batch}-{key}",
            date=START + timedelta(days=day),
            amount=Decimal(amount),
            direction=direction,
            description=f"CMS {key}",
        ),
        rzp_settlement=settlement,
        match_status=status,
        match_tier="TIER_3",
        **fields,
    )


async def _request(path: str):
    async with authenticated_client(transport=ASGITransport(app=app), base_url="http://test") as client:
        return await client.get(f"/api/v1/reconciliation/{path}")


async def _get(path: str) -> dict:
    response = await _request(path)
    assert response.status_code == 200, response.text
    return response.json()["data"]


async def _stage_rows(stage: str, **params) -> dict:
    return await _get("wf/records?" + urlencode({"limit": 200, "waterfall_stage": stage, **params}))


def _processed_refund(refund_id: str, settlement_id: str, amount: str) -> RazorpayRefund:
    return RazorpayRefund(
        refund_id=refund_id,
        payment_id=f"pay_{refund_id}",
        settlement_id=settlement_id,
        amount=Decimal(amount),
        status="processed",
        processed_at=START,
    )


def _money(data: dict, key: str) -> Decimal:
    return Decimal(str(data[key]))


async def _assert_parity(batch: str) -> dict:
    """Exact paisa agreement between the three endpoints, plus the waterfall's own arithmetic."""
    waterfall = await _get(f"{batch}/waterfall")
    tax = await _get(f"{batch}/tax-schedule")
    scorecard = await _get(f"{batch}/scorecard")

    for key in ("gross_volume", "mdr_fees", "gst_on_fees"):
        assert _money(waterfall, key) == _money(tax, key), key
    assert _money(waterfall, "tds_194o") == _money(tax, "actual_tds")
    assert waterfall["settlement_count"] == tax["settlement_count"]

    assert _money(waterfall, "net_bank_inflow") + _money(waterfall, "unlinked_bank_inflow") == _money(
        scorecard, "net_ingested_amount"
    )
    assert waterfall["total_records"] == scorecard["total_rows_processed"]
    assert waterfall["unresolved_records"] == sum(
        scorecard[f"total_{state}_count"] for state in ("suggested", "conflict", "exception", "pending")
    )
    if waterfall["is_in_balance"]:
        assert scorecard["is_in_balance"] is True

    deducted = sum(_money(waterfall, key) for key in DEDUCTIONS)
    assert _money(waterfall, "expected_net_inflow") == _money(waterfall, "gross_volume") - deducted
    assert _money(waterfall, "variance") == _money(waterfall, "expected_net_inflow") - _money(
        waterfall, "net_bank_inflow"
    )
    return waterfall


async def test_exact_paise_across_every_stage(db_session: AsyncSession):
    shared = _settlement("shared", "50000.01", "48819.99", "1000.01", "180.01")
    db_session.add_all(
        [
            # 1234567.89 - 24691.36 - 4444.44 - 12345.68 (reported TDS) = 1193086.41
            _log(
                "a", "1193086.41", _settlement("a", "1234567.89", "1193086.41", "24691.36", "4444.44", tds="12345.68")
            ),
            # Refund from the payload, TDS from the residual of gross - net - fees - GST - refunds.
            _log("b", "93.15", _settlement("b", "100.07", "93.15", "2.00", "0.36", refund_total="3.56")),
            # Two rows claim one settlement: its figures count once, both bank rows count.
            _log("c1", "48819.99", shared, status="CONFLICT"),
            _log("c2", "48819.99", shared, status="CONFLICT"),
            _log("d", "15000.10", _settlement("d", "15000.10", "15000.10"), direction="DEBIT"),
            _log("e", "18450.07", None, status="EXCEPTION"),
            _log("f", "0.03", None, status="PENDING_SETTLEMENT_DATA", direction="DEBIT"),
        ]
    )
    await db_session.commit()

    waterfall = await _assert_parity("wf")

    assert {key: waterfall[key] for key in AMOUNTS} == {
        "gross_volume": "1299668.07",
        "mdr_fees": "25693.37",
        "gst_on_fees": "4624.81",
        "tds_194o": "12346.68",  # 12345.68 reported + 1.00 residual on b
        "refund_deductions": "3.56",
        "expected_net_inflow": "1256999.65",
        "net_bank_inflow": "1275819.44",
        "variance": "-18819.79",
        "unlinked_bank_inflow": "18450.04",
    }
    assert (waterfall["total_records"], waterfall["settlement_count"]) == (7, 4)
    assert (waterfall["unlinked_records"], waterfall["unresolved_records"]) == (2, 4)
    assert waterfall["stage_counts"] == {
        "gross_volume": 5,
        "mdr_fees": 4,
        "gst_on_fees": 4,
        "tds_194o": 2,
        "refund_deductions": 1,
        "net_bank_inflow": 5,
    }
    assert waterfall["share_of_gross"] == {
        "mdr_fees": "1.98",
        "gst_on_fees": "0.36",
        "tds_194o": "0.95",
        "refund_deductions": "0.00",
        "net_bank_inflow": "98.17",
    }
    assert waterfall["is_in_balance"] is False


async def test_processed_refunds_stored_for_a_settlement_are_deducted(db_session: AsyncSession):
    db_session.add(_log("r", "930.00", _settlement("r", "1000.00", "976.40", "20.00", "3.60")))
    for refund_id, status, amount in (
        ("rfnd_1", "processed", "40.15"),
        ("rfnd_2", "processed", "6.25"),
        ("rfnd_3", "pending", "500.00"),
    ):
        db_session.add(
            RazorpayRefund(
                refund_id=refund_id,
                payment_id=f"pay_{refund_id}",
                settlement_id="setl_r",
                amount=Decimal(amount),
                status=status,
                processed_at=START,
            )
        )
    await db_session.commit()

    waterfall = await _assert_parity("wf")

    assert waterfall["refund_deductions"] == "46.40"
    assert waterfall["expected_net_inflow"] == "930.00"
    assert (waterfall["variance"], waterfall["is_in_balance"]) == ("0.00", True)


async def test_totals_cover_the_whole_batch_whatever_the_ledger_shows(db_session: AsyncSession):
    # 1,203 rows: more than the 200-row ledger window and the 1,000-row page the loader reads.
    rows = 1203
    db_session.add_all(
        [
            _log(
                f"row{i}",
                "96.64",
                _settlement(f"row{i}", "100.01", "96.64", "2.00", "0.36"),
                status="MATCHED" if i % 3 else "SUGGESTED",
                day=i % 28,
            )
            for i in range(rows)
        ]
    )
    await db_session.commit()

    window = await _get("wf/records?limit=200")
    assert (len(window["records"]), window["total_count"]) == (200, rows)
    waterfall = await _assert_parity("wf")

    assert waterfall["total_records"] == waterfall["settlement_count"] == rows
    assert waterfall["gross_volume"] == "120312.03"  # 1203 x 100.01
    assert waterfall["mdr_fees"] == "2406.00"
    assert waterfall["gst_on_fees"] == "433.08"
    assert waterfall["tds_194o"] == "1215.03"  # 1203 x 1.01
    assert waterfall["net_bank_inflow"] == "116257.92"
    assert waterfall["variance"] == "0.00"
    # Ledger filters, search, date range and paging parameters do not reach the waterfall.
    filtered = await _get(
        "wf/waterfall?status=MATCHED&search=row7&diagnostic=FEE_DEDUCTION&limit=10&from_date=2026-01-02&to_date=2026-01-03"
    )
    assert filtered == waterfall


async def test_superseded_rows_and_other_batches_are_left_out(db_session: AsyncSession):
    old = _log("old", "500.00", _settlement("old", "500.00", "500.00"), superseded=True)
    db_session.add_all(
        [
            old,
            _log("new", "10.00", _settlement("new", "10.00", "10.00")),
            _log("elsewhere", "999.00", _settlement("elsewhere", "999.00", "999.00"), batch="other"),
        ]
    )
    await db_session.commit()

    waterfall = await _assert_parity("wf")

    assert (waterfall["total_records"], waterfall["gross_volume"], waterfall["net_bank_inflow"]) == (
        1,
        "10.00",
        "10.00",
    )
    assert waterfall["is_in_balance"] is True


@pytest.mark.parametrize(
    ("status", "human_action", "balanced"),
    [
        ("MATCHED", None, True),
        ("SUGGESTED", "APPROVED", True),
        ("CONFLICT", "RESOLVED", True),
        ("SUGGESTED", None, False),
        ("CONFLICT", None, False),
        ("EXCEPTION", "DENIED", False),
    ],
)
async def test_in_balance_needs_settled_rows_as_well_as_zero_variance(
    db_session: AsyncSession, status: str, human_action: str | None, balanced: bool
):
    db_session.add(_log("one", "10.00", _settlement("one", "10.00", "10.00"), status=status, human_action=human_action))
    await db_session.commit()

    waterfall = await _assert_parity("wf")

    assert waterfall["variance"] == "0.00"
    assert waterfall["is_in_balance"] is balanced


async def test_unlinked_row_keeps_the_waterfall_out_of_balance(db_session: AsyncSession):
    db_session.add_all([_log("x", "10.00", _settlement("x", "10.00", "10.00")), _log("y", "5.00", None)])
    await db_session.commit()

    waterfall = await _assert_parity("wf")

    assert (waterfall["variance"], waterfall["unlinked_records"], waterfall["is_in_balance"]) == ("0.00", 1, False)


async def test_empty_batch_returns_zero_strings():
    waterfall = await _get("nothing-here/waterfall")

    assert {waterfall[key] for key in AMOUNTS} == {"0.00"}
    assert set(waterfall["share_of_gross"].values()) == {"0.00"}
    assert (waterfall["total_records"], waterfall["is_in_balance"]) == (0, False)


async def test_seeded_demo_batch_agrees_across_all_three_endpoints():
    async with authenticated_client(transport=ASGITransport(app=app), base_url="http://test") as client:
        seeded = await client.post("/api/v1/demo/seed?count=60&batch_id=demo")
    assert seeded.status_code == 200, seeded.text

    waterfall = await _assert_parity("demo")

    assert waterfall["total_records"] == seeded.json()["data"]["total_bank_transactions"]
    assert _money(waterfall, "gross_volume") > 0
    assert all(isinstance(waterfall[key], str) and waterfall[key][-3] == "." for key in AMOUNTS)


async def test_each_card_filters_the_ledger_to_the_rows_behind_its_count_and_total(db_session: AsyncSession):
    shared = _settlement("shared", "500.00", "490.00", "10.00")
    db_session.add_all(
        [
            _log(
                "fee",
                "975.00",
                _settlement("fee", "1000.00", "975.00", "12.00", "3.00", tds="10.00"),
                diagnostic_type="FEE_DEDUCTION",
            ),
            # Processed refunds stored for the settlement, on a row the engine called an exact match.
            _log("refund", "953.60", _settlement("refund", "1000.00", "953.60"), diagnostic_type="EXACT_MATCH"),
            _processed_refund("rfnd_x", "setl_refund", "46.40"),
            # Unresolved rows still count towards gross and net bank inflow.
            _log("c1", "490.00", shared, status="CONFLICT", diagnostic_type="FEE_DEDUCTION"),
            _log("c2", "490.00", shared, status="CONFLICT", diagnostic_type="FEE_DEDUCTION"),
            _log("sug", "200.00", _settlement("sug", "200.00", "200.00"), status="SUGGESTED"),
            _log("debit", "75.00", _settlement("debit", "75.00", "75.00"), direction="DEBIT"),
            _log("loose", "18.00", None, status="EXCEPTION"),
        ]
    )
    await db_session.commit()

    waterfall = await _assert_parity("wf")
    linked = {"fee", "refund", "c1", "c2", "sug", "debit"}
    expected = {
        "GROSS": linked,
        "MDR_FEE": {"fee", "c1", "c2"},
        "GST_TAX": {"fee"},
        "TDS_194O": {"fee"},
        "REFUNDS": {"refund"},
        "NET_CREDIT": linked,
    }
    for stage, keys in expected.items():
        window = await _stage_rows(stage)
        assert window["total_count"] == waterfall["stage_counts"][STAGE_COUNTS[stage]] == len(keys), stage
        assert {row["bank_description"] for row in window["records"]} == {f"CMS {key}" for key in keys}, stage

    net = await _stage_rows("NET_CREDIT")
    signed = sum(
        -Decimal(row["bank_amount"]) if row["bank_direction"] == "DEBIT" else Decimal(row["bank_amount"])
        for row in net["records"]
    )
    assert signed == _money(waterfall, "net_bank_inflow")
    assert {row["match_status"] for row in net["records"]} == {"MATCHED", "CONFLICT", "SUGGESTED"}
    # What the cards used to open instead: the REFUND_ADJUSTED diagnostic and the MATCHED tab.
    assert (await _get("wf/records?limit=200&diagnostic=REFUND_ADJUSTED"))["total_count"] == 0
    assert (await _get("wf/records?limit=200&status=MATCHED"))["total_count"] == 3
    # The stage narrows the other ledger filters rather than replacing them.
    assert (await _stage_rows("MDR_FEE", status="CONFLICT"))["total_count"] == 2
    assert (await _stage_rows("MDR_FEE", q="CMS fee"))["total_count"] == 1


async def test_stage_filter_pages_by_stage_and_rejects_unknown_stages(db_session: AsyncSession):
    db_session.add_all(
        [_log(f"r{i}", "98.00", _settlement(f"r{i}", "100.00", "98.00", "2.00"), day=i) for i in range(3)]
    )
    await db_session.commit()

    first = await _stage_rows("MDR_FEE", limit=2)
    assert (first["total_count"], len(first["records"]), first["has_more"]) == (3, 2, True)
    rest = await _stage_rows("MDR_FEE", limit=2, cursor=first["next_cursor"])
    assert len(rest["records"]) == 1
    assert {row["id"] for row in first["records"] + rest["records"]} == {
        row["id"] for row in (await _stage_rows("GROSS"))["records"]
    }
    # A cursor belongs to the stage it was issued for.
    other = await _request(
        "wf/records?" + urlencode({"limit": 2, "waterfall_stage": "GROSS", "cursor": first["next_cursor"]})
    )
    assert other.status_code == 400

    nothing = await _stage_rows("REFUNDS")
    assert (nothing["total_count"], nothing["records"]) == (0, [])
    legacy = await _get("wf/records?page=1&page_size=10&waterfall_stage=REFUNDS")
    assert (legacy["total_count"], legacy["records"]) == (0, [])
    assert (await _request("wf/records?limit=10&waterfall_stage=FEES")).status_code == 422
