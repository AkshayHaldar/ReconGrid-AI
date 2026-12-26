"""Tally Prime XML export: voucher shape and the Dr == Cr invariant."""

import xml.etree.ElementTree as ET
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
    CLEARING_LEDGER,
    CUSTOMER_REFUNDS_LEDGER,
    GATEWAY_CHARGES_LEDGER,
    INPUT_GST_LEDGER,
    TDS_RECEIVABLE_LEDGER,
    build_tally_xml,
)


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


def amounts(voucher):
    return [
        (e.findtext("LEDGERNAME"), Decimal(e.findtext("AMOUNT")), e.findtext("ISDEEMEDPOSITIVE"))
        for e in voucher.findall("ALLLEDGERENTRIES.LIST")
    ]


def test_matched_settlement_becomes_balanced_journal_voucher():
    export = build_tally_xml([make_log()])
    root = ET.fromstring(export.xml)
    voucher = root.find(".//VOUCHER")
    assert voucher.get("VCHTYPE") == "Journal" and voucher.get("ACTION") == "Create"
    assert voucher.findtext("DATE") == "20260814"
    entries = amounts(voucher)
    assert [e[0] for e in entries] == ["Bank Account", GATEWAY_CHARGES_LEDGER, INPUT_GST_LEDGER, CLEARING_LEDGER]
    # Tally: debits negative + ISDEEMEDPOSITIVE Yes, credits positive; the lot sums to zero.
    assert sum(a for _, a, _ in entries) == Decimal("0.00")
    assert entries[-1] == (CLEARING_LEDGER, Decimal("50000.00"), "No")
    assert export.voucher_count == 1 and export.skipped == []


def test_envelope_structure_and_udf_namespace():
    root = ET.fromstring(build_tally_xml([make_log()]).xml)
    assert root.tag == "ENVELOPE"
    assert root.findtext("HEADER/TALLYREQUEST") == "Import Data"
    assert root.findtext("BODY/IMPORTDATA/REQUESTDESC/REPORTNAME") == "Vouchers"
    assert 'xmlns:UDF="TallyUDF"' in build_tally_xml([make_log()]).xml


def test_every_voucher_balances_across_a_batch():
    logs = [
        make_log(
            setl=f"setl_{i}",
            gross=Decimal(g),
            bank=Decimal(g) - Decimal("118.00"),
            fee=Decimal("100.00"),
            tax=Decimal("18.00"),
        )
        for i, g in enumerate(["1000.00", "2500.50", "99999.99"])
    ]
    root = ET.fromstring(build_tally_xml(logs).xml)
    vouchers = root.findall(".//VOUCHER")
    assert len(vouchers) == 3
    assert all(sum(a for _, a, _ in amounts(v)) == Decimal("0.00") for v in vouchers)


def test_unbalanced_record_is_skipped_and_reported_not_written():
    bad = make_log(setl="setl_bad", bank=Decimal("49000.00"))  # short by 100.00
    export = build_tally_xml([bad, make_log(setl="setl_ok")])
    assert export.voucher_count == 1
    assert export.skipped == ["setl_bad"]
    assert "setl_bad" not in export.xml


def test_zero_fee_and_tax_lines_are_omitted():
    export = build_tally_xml([make_log(bank=Decimal("50000.00"), fee=Decimal("0.00"), tax=Decimal("0.00"))])
    names = [e[0] for e in amounts(ET.fromstring(export.xml).find(".//VOUCHER"))]
    assert names == ["Bank Account", CLEARING_LEDGER]


def test_only_matched_records_with_both_sides_are_exported():
    logs = [make_log(setl="s1", status="SUGGESTED"), make_log(setl="s2", with_rzp=False)]
    export = build_tally_xml(logs)
    assert export.voucher_count == 0 and ET.fromstring(export.xml).find(".//VOUCHER") is None


def test_special_characters_are_escaped():
    log = make_log(setl="setl_a&b<c>")
    assert ET.fromstring(build_tally_xml([log]).xml).findtext(".//VOUCHERNUMBER") == "setl_a&b<c>"


def test_tds_deduction_adds_receivable_debit():
    log = make_log(bank=Decimal("48600.00"))
    log.diagnostic_type = "TDS_194O_DEDUCTION"
    entries = amounts(ET.fromstring(build_tally_xml([log]).xml).find(".//VOUCHER"))
    assert (TDS_RECEIVABLE_LEDGER, Decimal("-500.00"), "Yes") in entries
    assert sum(amount for _, amount, _ in entries) == Decimal("0.00")


def test_refund_adjustment_adds_suspense_debit_only_when_netted():
    log = make_log(bank=Decimal("47100.00"))
    log.rzp_settlement.raw_payload = {"refund_total": "2000.00"}
    log.diagnostic_type = "REFUND_ADJUSTED"
    entries = amounts(ET.fromstring(build_tally_xml([log]).xml).find(".//VOUCHER"))
    assert (CUSTOMER_REFUNDS_LEDGER, Decimal("-2000.00"), "Yes") in entries
    assert sum(amount for _, amount, _ in entries) == Decimal("0.00")

    log.diagnostic_type = "FEE_DEDUCTION"
    assert build_tally_xml([log]).skipped == [log.rzp_settlement.settlement_id]


def test_compound_tds_and_refund_settlement_balances():
    log = make_log(bank=Decimal("46600.00"))
    log.diagnostic_type = "REFUND_ADJUSTED"
    log.diagnostic_note = "Refund clawback + 1% TDS + gateway fee"
    log.rzp_settlement.raw_payload = {"refund_total": "2000.00"}
    export = build_tally_xml([log])
    entries = amounts(ET.fromstring(export.xml).find(".//VOUCHER"))
    assert [name for name, _, _ in entries] == [
        "Bank Account",
        GATEWAY_CHARGES_LEDGER,
        INPUT_GST_LEDGER,
        TDS_RECEIVABLE_LEDGER,
        CUSTOMER_REFUNDS_LEDGER,
        CLEARING_LEDGER,
    ]
    assert sum(amount for _, amount, _ in entries) == Decimal("0.00")
    assert export.voucher_count == 1 and export.skipped == []


@pytest.mark.parametrize("diagnostic_type", ["EXACT_MATCH", "FEE_DEDUCTION"])
def test_unrelated_tds_note_does_not_add_receivable_debit(diagnostic_type):
    log = make_log()
    log.diagnostic_type = diagnostic_type
    log.diagnostic_note = "UTR TDS-REF-123; no tax deduction in this settlement"
    export = build_tally_xml([log])
    entries = amounts(ET.fromstring(export.xml).find(".//VOUCHER"))
    assert TDS_RECEIVABLE_LEDGER not in [name for name, _, _ in entries]
    assert export.voucher_count == 1 and export.skipped == []


@pytest.mark.parametrize("refund_total", ["0", "-100.00"])
def test_nonpositive_refund_total_never_creates_inverted_debit(refund_total):
    log = make_log()
    log.diagnostic_type = "REFUND_ADJUSTED"
    log.rzp_settlement.raw_payload = {"refund_total": refund_total}
    export = build_tally_xml([log])
    entries = amounts(ET.fromstring(export.xml).find(".//VOUCHER"))
    assert CUSTOMER_REFUNDS_LEDGER not in [name for name, _, _ in entries]
    assert export.voucher_count == 1 and export.skipped == []


@pytest.mark.parametrize("refund_total", ["bad amount", object()])
def test_malformed_refund_total_cannot_abort_batch_export(refund_total):
    bad = make_log(setl="setl_bad", bank=Decimal("47100.00"))
    bad.diagnostic_type = "REFUND_ADJUSTED"
    bad.rzp_settlement.raw_payload = {"refund_total": refund_total}
    good = make_log(setl="setl_good")
    export = build_tally_xml([bad, good])
    assert export.voucher_count == 1
    assert export.skipped == ["setl_bad"]
    assert "setl_good" in export.xml


def test_tds_with_estimated_gateway_fees_is_posted_only_when_exactly_balanced():
    log = make_log(
        gross=Decimal("100000.00"),
        bank=Decimal("96640.00"),
        fee=Decimal("0.00"),
        tax=Decimal("0.00"),
    )
    log.diagnostic_type = "TDS_194O_DEDUCTION"
    export = build_tally_xml([log])
    entries = amounts(ET.fromstring(export.xml).find(".//VOUCHER"))
    assert (GATEWAY_CHARGES_LEDGER, Decimal("-2000.00"), "Yes") in entries
    assert (INPUT_GST_LEDGER, Decimal("-360.00"), "Yes") in entries
    assert (TDS_RECEIVABLE_LEDGER, Decimal("-1000.00"), "Yes") in entries
    assert sum(amount for _, amount, _ in entries) == Decimal("0.00")
    assert export.voucher_count == 1

    log.bank_transaction.amount = Decimal("96639.99")
    assert build_tally_xml([log]).skipped == [log.rzp_settlement.settlement_id]


def test_custom_ledger_names_are_used_without_changing_voucher_balance():
    export = build_tally_xml(
        [make_log()],
        bank_ledger="HDFC Bank Current A/c",
        charges_ledger="Razorpay Processing Fees",
        gst_ledger="Input GST & Credits",
        clearing_ledger="Razorpay Clearing <2026>",
    )
    entries = amounts(ET.fromstring(export.xml).find(".//VOUCHER"))
    assert [name for name, _, _ in entries] == [
        "HDFC Bank Current A/c",
        "Razorpay Processing Fees",
        "Input GST & Credits",
        "Razorpay Clearing <2026>",
    ]
    assert sum(amount for _, amount, _ in entries) == Decimal("0.00")
    assert export.voucher_count == 1 and export.skipped == []


def test_compound_deductions_preserve_custom_ledger_names():
    log = make_log(bank=Decimal("46600.00"))
    log.diagnostic_type = "REFUND_ADJUSTED"
    log.diagnostic_note = "Refund clawback + 1% TDS + gateway fee"
    log.rzp_settlement.raw_payload = {"refund_total": "2000.00"}

    export = build_tally_xml(
        [log],
        bank_ledger="HDFC Bank",
        charges_ledger="Razorpay Fees",
        gst_ledger="Input GST",
        clearing_ledger="Razorpay Clearing",
    )
    entries = amounts(ET.fromstring(export.xml).find(".//VOUCHER"))
    assert [name for name, _, _ in entries] == [
        "HDFC Bank",
        "Razorpay Fees",
        "Input GST",
        TDS_RECEIVABLE_LEDGER,
        CUSTOMER_REFUNDS_LEDGER,
        "Razorpay Clearing",
    ]
    assert sum(amount for _, amount, _ in entries) == Decimal("0.00")
    assert export.voucher_count == 1 and export.skipped == []


@pytest.mark.parametrize("invalid_name", ["Bad\x00Name", "Bad\x0bName", "Bad\ud800Name", "Bad\ufffeName", " "])
@pytest.mark.parametrize("ledger_key", ["bank_ledger", "charges_ledger", "gst_ledger", "clearing_ledger"])
def test_invalid_xml_ledger_names_are_rejected(ledger_key, invalid_name):
    with pytest.raises(ValueError, match="XML 1.0"):
        build_tally_xml([make_log()], **{ledger_key: invalid_name})


def test_export_endpoint_rejects_xml_forbidden_ledger_name(monkeypatch):
    class StubRepo:
        async def get_active_logs(self, **kwargs):
            return [make_log()], 1

    monkeypatch.setattr(reconciliation_api, "ReconciliationRepository", lambda db: StubRepo())
    app = FastAPI()
    app.include_router(reconciliation_api.router)
    app.dependency_overrides[reconciliation_api.get_db] = lambda: object()

    with TestClient(app) as client:
        response = client.get(
            "/reconciliation/default/export-tally-xml",
            params={"bank_ledger": "Bad\x01Name"},
        )
    assert response.status_code == 422
    assert "XML 1.0" in response.json()["detail"]


@pytest.mark.parametrize("ledger_key", ["bank_ledger", "charges_ledger", "gst_ledger", "clearing_ledger"])
def test_export_endpoint_rejects_overlong_ledger_name(ledger_key):
    app = FastAPI()
    app.include_router(reconciliation_api.router)
    app.dependency_overrides[reconciliation_api.get_db] = lambda: object()

    with TestClient(app) as client:
        response = client.get(
            "/reconciliation/default/export-tally-xml",
            params={ledger_key: "A" * 256},
        )

    assert response.status_code == 422
    assert response.json()["detail"][0]["loc"][-1] == ledger_key


def test_export_endpoint_accepts_custom_ledger_query_parameters(monkeypatch):
    class StubRepo:
        async def get_active_logs(self, **kwargs):
            assert kwargs["batch_id"] == "test-batch"
            return [make_log()], 1

    monkeypatch.setattr(reconciliation_api, "ReconciliationRepository", lambda db: StubRepo())
    app = FastAPI()
    app.include_router(reconciliation_api.router)
    app.dependency_overrides[reconciliation_api.get_db] = lambda: object()

    with TestClient(app) as client:
        response = client.get(
            "/reconciliation/test-batch/export-tally-xml",
            params={
                "bank_ledger": "HDFC Bank Current A/c",
                "charges_ledger": "Razorpay Processing Fees",
                "gst_ledger": "Input GST & Credits",
                "clearing_ledger": "Razorpay Clearing <2026>",
            },
        )

    assert response.status_code == 200
    entries = amounts(ET.fromstring(response.text).find(".//VOUCHER"))
    assert [name for name, _, _ in entries] == [
        "HDFC Bank Current A/c",
        "Razorpay Processing Fees",
        "Input GST & Credits",
        "Razorpay Clearing <2026>",
    ]
    assert sum(amount for _, amount, _ in entries) == Decimal("0.00")


def make_debit_log(*, bank=Decimal("49100.00"), diagnostic_type="REVERSAL", setl="setl_reversed"):
    log = make_log(bank=bank, setl=setl)
    log.bank_transaction.direction = "DEBIT"
    log.diagnostic_type = diagnostic_type
    return log


@pytest.mark.parametrize(
    ("amount", "diagnostic_type"),
    [
        (Decimal("49100.00"), "REVERSAL"),
        # A partial clawback matches neither the net nor the gross payout.
        (Decimal("1250.50"), "REVERSAL"),
        # A debit equal to the net payout is stored as an exact UTR match.
        (Decimal("49100.00"), "EXACT_MATCH"),
    ],
)
def test_bank_debit_credits_the_bank_and_debits_clearing(amount, diagnostic_type):
    export = build_tally_xml([make_debit_log(bank=amount, diagnostic_type=diagnostic_type)])
    voucher = ET.fromstring(export.xml).find(".//VOUCHER")

    assert amounts(voucher) == [(CLEARING_LEDGER, -amount, "Yes"), ("Bank Account", amount, "No")]
    assert voucher.findtext("NARRATION") == "Razorpay reversal setl_reversed UTR ICIC009283"
    assert export.voucher_count == 1 and export.skipped == []


def test_reversal_uses_custom_ledgers_and_leaves_credit_vouchers_alone():
    export = build_tally_xml(
        [make_log(setl="setl_paid"), make_debit_log()], bank_ledger="HDFC Bank", clearing_ledger="Clearing"
    )
    paid, reversed_ = ET.fromstring(export.xml).findall(".//VOUCHER")

    assert amounts(paid)[0] == ("HDFC Bank", Decimal("-49100.00"), "Yes")
    assert amounts(paid)[-1] == ("Clearing", Decimal("50000.00"), "No")
    assert paid.findtext("NARRATION").startswith("Razorpay settlement setl_paid")
    assert amounts(reversed_) == [
        ("Clearing", Decimal("-49100.00"), "Yes"),
        ("HDFC Bank", Decimal("49100.00"), "No"),
    ]


def test_unmatched_reversal_is_not_exported():
    log = make_debit_log()
    log.match_status = "SUGGESTED"
    assert build_tally_xml([log]).voucher_count == 0
