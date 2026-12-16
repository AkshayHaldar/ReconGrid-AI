"""Zoho Books Manual Journal CSV export: balanced journals and safe CSV cells."""

import csv
import io
from datetime import UTC, datetime
from decimal import Decimal

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.v1 import reconciliation as reconciliation_api
from app.models.bank_transaction import BankTransaction
from app.models.razorpay_settlement import RazorpaySettlement
from app.models.reconciliation_log import ReconciliationLog
from app.services.tally_export import (
    BANK_LEDGER,
    CLEARING_LEDGER,
    CUSTOMER_REFUNDS_LEDGER,
    GATEWAY_CHARGES_LEDGER,
    INPUT_GST_LEDGER,
    TDS_RECEIVABLE_LEDGER,
)
from app.services.zoho_export import ZOHO_JOURNAL_HEADERS, _csv_text, build_zoho_csv


def make_log(
    *,
    bank=Decimal("49100.00"),
    gross=Decimal("50000.00"),
    fee=Decimal("762.71"),
    tax=Decimal("137.29"),
    status="MATCHED",
    setl="setl_abc123",
    with_rzp=True,
):
    now = datetime(2026, 8, 14, tzinfo=UTC)
    bank_tx = BankTransaction(
        id="b-" + setl,
        amount=bank,
        date=now,
        direction="CREDIT",
        utr="ICIC009283",
        description="CMS",
        row_hash="h" + setl,
    )
    rzp = RazorpaySettlement(
        id="r-" + setl,
        settlement_id=setl,
        amount=bank,
        gross_amount=gross,
        fees=fee,
        tax=tax,
        utr="ICIC009283",
        settlement_created_at=now,
    )
    return ReconciliationLog(
        id="l-" + setl,
        bank_tx_id=bank_tx.id,
        rzp_settlement_id=rzp.id,
        match_status=status,
        match_tier="TIER_3",
        delta_amount=Decimal("0.00"),
        diagnostic_type="FEE_DEDUCTION",
        diagnostic_note="n",
        bank_transaction=bank_tx,
        rzp_settlement=rzp if with_rzp else None,
        matched_at=now,
    )


def read_rows(csv_text):
    return list(csv.DictReader(io.StringIO(csv_text, newline="")))


def rows_by_journal(csv_text):
    journals = {}
    for row in read_rows(csv_text):
        journals.setdefault(row["Journal Number"], []).append(row)
    return journals


def assert_balanced(rows):
    debits = sum(Decimal(row["Debit"]) for row in rows)
    credits = sum(Decimal(row["Credit"]) for row in rows)
    assert debits - credits == Decimal("0.00")


def test_csv_header_matches_zoho_manual_journal_import_columns():
    export = build_zoho_csv([])
    assert export.csv.splitlines()[0].split(",") == list(ZOHO_JOURNAL_HEADERS)
    assert export.voucher_count == 0
    assert export.skipped == []


def test_exact_match_exports_balanced_zoho_journal():
    log = make_log(
        bank=Decimal("50000.00"),
        gross=Decimal("50000.00"),
        fee=Decimal("0.00"),
        tax=Decimal("0.00"),
    )
    log.diagnostic_type = "EXACT_MATCH"

    export = build_zoho_csv([log])
    rows = read_rows(export.csv)

    assert export.voucher_count == 1
    assert export.skipped == []
    assert len(rows) == 2
    assert rows[0]["Journal Date"] == "2026-08-14"
    assert rows[0]["Journal Number"] == "setl_abc123"
    assert [(r["Account Name"], r["Debit"], r["Credit"]) for r in rows] == [
        (BANK_LEDGER, "50000.00", "0.00"),
        (CLEARING_LEDGER, "0.00", "50000.00"),
    ]
    assert_balanced(rows)


def test_fee_deduction_splits_bank_charges_gst_and_clearing_credit():
    log = make_log()
    log.diagnostic_type = "FEE_DEDUCTION"

    export = build_zoho_csv([log])
    rows = read_rows(export.csv)

    assert export.voucher_count == 1
    assert export.skipped == []
    assert [(r["Account Name"], r["Debit"], r["Credit"]) for r in rows] == [
        (BANK_LEDGER, "49100.00", "0.00"),
        (GATEWAY_CHARGES_LEDGER, "762.71", "0.00"),
        (INPUT_GST_LEDGER, "137.29", "0.00"),
        (CLEARING_LEDGER, "0.00", "50000.00"),
    ]
    assert_balanced(rows)


def test_tds_194o_deduction_adds_receivable_debit_and_balances():
    log = make_log(bank=Decimal("48600.00"))
    log.diagnostic_type = "TDS_194O_DEDUCTION"

    export = build_zoho_csv([log])
    rows = read_rows(export.csv)

    assert export.voucher_count == 1
    assert export.skipped == []
    assert (TDS_RECEIVABLE_LEDGER, "500.00", "0.00") in [(r["Account Name"], r["Debit"], r["Credit"]) for r in rows]
    assert_balanced(rows)


def test_refund_adjusted_adds_customer_refunds_suspense_debit_and_balances():
    log = make_log(bank=Decimal("47100.00"))
    log.diagnostic_type = "REFUND_ADJUSTED"
    log.rzp_settlement.raw_payload = {"refund_total": "2000.00"}

    export = build_zoho_csv([log])
    rows = read_rows(export.csv)

    assert export.voucher_count == 1
    assert export.skipped == []
    assert (CUSTOMER_REFUNDS_LEDGER, "2000.00", "0.00") in [(r["Account Name"], r["Debit"], r["Credit"]) for r in rows]
    assert_balanced(rows)


def test_every_exported_journal_is_balanced_in_decimal():
    logs = [
        make_log(
            setl=f"setl_{i}", gross=Decimal(gross), bank=Decimal(bank), fee=Decimal("100.00"), tax=Decimal("18.00")
        )
        for i, (gross, bank) in enumerate(
            [
                ("1000.00", "882.00"),
                ("2500.50", "2382.50"),
                ("99999.99", "98881.99"),
            ]
        )
    ]
    logs[2].diagnostic_type = "TDS_194O_DEDUCTION"
    export = build_zoho_csv(logs)

    journals = rows_by_journal(export.csv)
    assert export.voucher_count == 3
    assert len(journals) == 3
    for rows in journals.values():
        assert_balanced(rows)

    total_debits = sum(Decimal(row["Debit"]) for row in read_rows(export.csv))
    total_credits = sum(Decimal(row["Credit"]) for row in read_rows(export.csv))
    assert total_debits - total_credits == Decimal("0.00")


def test_unbalanced_and_unlinked_records_are_skipped_and_reported():
    bad = make_log(setl="setl_bad", bank=Decimal("49000.00"))
    unlinked = make_log(setl="setl_unlinked", with_rzp=False)
    good = make_log(setl="setl_ok")

    export = build_zoho_csv([bad, unlinked, good])

    assert export.voucher_count == 1
    assert export.skipped == ["setl_bad", unlinked.rzp_settlement_id]
    rows = read_rows(export.csv)
    assert {row["Journal Number"] for row in rows} == {"setl_ok"}
    assert_balanced(rows)


def test_only_matched_logs_are_exported():
    export = build_zoho_csv([make_log(status="SUGGESTED"), make_log(status="EXCEPTION")])
    assert export.voucher_count == 0
    assert export.skipped == []
    assert read_rows(export.csv) == []


def test_bank_debit_reversal_credits_bank_and_debits_clearing():
    log = make_log(bank=Decimal("49100.00"), setl="setl_reversal")
    log.bank_transaction.direction = "DEBIT"
    log.diagnostic_type = "REVERSAL"

    export = build_zoho_csv([log])
    rows = read_rows(export.csv)

    assert [(r["Account Name"], r["Debit"], r["Credit"]) for r in rows] == [
        (CLEARING_LEDGER, "49100.00", "0.00"),
        (BANK_LEDGER, "0.00", "49100.00"),
    ]
    assert_balanced(rows)


@pytest.mark.parametrize(
    "value",
    [
        "=SUM(A1:A2)",
        "+1+1",
        "-1+1",
        "@SUM(A1:A2)",
        "\t=1+1",
        "\r=1+1",
        "  =1+1",
        "\ufeff=1+1",
    ],
)
def test_csv_text_neutralizes_formula_prefixes(value):
    assert _csv_text(value) == "'" + value


def test_formula_cells_are_escaped_in_exported_csv():
    log = make_log(setl="=cmd|' /C calc'!A0")
    log.bank_transaction.utr = "+SUM(A1:A2)"
    log.bank_transaction.description = "-2+3"
    log.diagnostic_note = "@evil"
    log.rzp_settlement.settlement_id = "=cmd|' /C calc'!A0"

    export = build_zoho_csv([log])
    rows = read_rows(export.csv)

    assert export.voucher_count == 1
    assert all(row["Journal Number"].startswith("'=") for row in rows)
    assert all(row["Reference Number"].startswith("'+") for row in rows)
    assert all(row["Description"].startswith("'-") for row in rows)
    assert all(not any(cell[:1] in "=+-@\t\r" for cell in row.values()) for row in rows)


def test_custom_ledger_names_and_sanitizer_are_used():
    log = make_log()
    export = build_zoho_csv(
        [log],
        bank_ledger="=HDFC Bank",
        charges_ledger="+Razorpay Fees",
        gst_ledger="-Input GST",
        clearing_ledger="@Razorpay Clearing",
    )
    rows = read_rows(export.csv)
    assert [row["Account Name"] for row in rows] == [
        "'=HDFC Bank",
        "'+Razorpay Fees",
        "'-Input GST",
        "'@Razorpay Clearing",
    ]
    assert_balanced(rows)


def test_export_endpoint_returns_csv_and_skipped_header(monkeypatch):
    logs = [
        make_log(setl="setl_bad", bank=Decimal("49000.00")),
        make_log(setl="setl_unlinked", with_rzp=False),
        make_log(setl="setl_ok"),
    ]

    class StubRepo:
        async def get_active_logs(self, **kwargs):
            assert kwargs["batch_id"] == "test-batch"
            return logs, len(logs)

    monkeypatch.setattr(reconciliation_api, "ReconciliationRepository", lambda db: StubRepo())
    app = FastAPI()
    app.include_router(reconciliation_api.router)
    app.dependency_overrides[reconciliation_api.get_db] = lambda: object()

    with TestClient(app) as client:
        response = client.get("/reconciliation/test-batch/export-zoho")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/csv")
    assert response.headers["x-skipped-vouchers"] == "2"
    assert "reconciliation_zoho_journals.csv" in response.headers["content-disposition"]
    rows = read_rows(response.text)
    assert {row["Journal Number"] for row in rows} == {"setl_ok"}
    assert_balanced(rows)


def test_export_endpoint_accepts_custom_ledger_query_parameters(monkeypatch):
    class StubRepo:
        async def get_active_logs(self, **kwargs):
            return [make_log()], 1

    monkeypatch.setattr(reconciliation_api, "ReconciliationRepository", lambda db: StubRepo())
    app = FastAPI()
    app.include_router(reconciliation_api.router)
    app.dependency_overrides[reconciliation_api.get_db] = lambda: object()

    with TestClient(app) as client:
        response = client.get(
            "/reconciliation/default/export-zoho",
            params={
                "bank_ledger": "HDFC Bank Current A/c",
                "charges_ledger": "Razorpay Processing Fees",
                "gst_ledger": "Input GST & Credits",
                "clearing_ledger": "Razorpay Clearing <2026>",
            },
        )

    assert response.status_code == 200
    rows = read_rows(response.text)
    assert [row["Account Name"] for row in rows] == [
        "HDFC Bank Current A/c",
        "Razorpay Processing Fees",
        "Input GST & Credits",
        "Razorpay Clearing <2026>",
    ]
    assert_balanced(rows)
