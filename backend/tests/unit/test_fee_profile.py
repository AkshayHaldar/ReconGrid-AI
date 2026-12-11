"""Merchant fee profile rules in diagnostics and Tally export."""

from datetime import UTC, datetime
from decimal import Decimal

from app.models.bank_transaction import BankTransaction
from app.models.razorpay_settlement import RazorpaySettlement
from app.models.reconciliation_log import ReconciliationLog
from app.services.diagnostics import DiagnosticsService
from app.services.fee_profile import FeeProfile, FeeRule
from app.services.tally_export import build_voucher_lines, is_balanced

GST = Decimal("0.18")


def make(bank_amount: str, fees: str = "0.00", tax: str = "0.00"):
    bank = BankTransaction(
        date=datetime.now(UTC), amount=Decimal(bank_amount), direction="CREDIT", description="CMS", row_hash="f"
    )
    settlement = RazorpaySettlement(
        settlement_id="setl_f",
        amount=Decimal(bank_amount) - Decimal("500.00"),
        gross_amount=Decimal("100000.00"),
        fees=Decimal(fees),
        tax=Decimal(tax),
    )
    return bank, settlement


def run(bank_amount: str, *rules: FeeRule, tds: bool = True, **fees):
    bank, settlement = make(bank_amount, **fees)
    profile = FeeProfile(rules=rules, gst_rate=GST, apply_tds_194o=tds) if rules else None
    return DiagnosticsService.evaluate_delta(bank, settlement, fee_profile=profile)


def test_custom_mdr_matches_with_and_without_tds():
    rule = FeeRule("Negotiated", Decimal("0.0175"))
    plain = run("97935.00", rule)
    assert (plain.match_status, plain.diagnostic_type, plain.delta_amount) == (
        "MATCHED",
        "FEE_DEDUCTION",
        Decimal("2065.00"),
    )
    assert "Negotiated" in plain.diagnostic_note
    with_tds = run("96935.00", rule)
    assert (with_tds.match_status, with_tds.diagnostic_type) == ("MATCHED", "TDS_194O_DEDUCTION")


def test_zero_mdr_upi_with_tds_and_flat_payout_fee():
    assert run("99000.00", FeeRule("UPI", Decimal("0"))).diagnostic_type == "TDS_194O_DEDUCTION"
    flat = run("99994.10", FeeRule("IMPS payout", Decimal("0"), Decimal("5.00")), tds=False)
    assert (flat.match_status, flat.delta_amount) == ("MATCHED", Decimal("5.90"))


def test_tds_is_ignored_when_the_profile_turns_it_off():
    assert run("99000.00", FeeRule("UPI", Decimal("0")), tds=False).match_status == "EXCEPTION"


def test_two_different_deductions_within_tolerance_are_only_suggested():
    result = run("97640.40", FeeRule("A", Decimal("0.02")), FeeRule("B", Decimal("0.020005")), tds=False)
    assert result.match_status == "SUGGESTED"
    assert "'A'" in result.diagnostic_note and "'B'" in result.diagnostic_note


def test_rules_with_the_same_deduction_cite_the_first():
    result = run("97640.00", FeeRule("First", Decimal("0.02")), FeeRule("Second", Decimal("0.02")))
    assert result.match_status == "MATCHED"
    assert "First" in result.diagnostic_note and "Second" not in result.diagnostic_note


def test_profile_replaces_the_standard_estimate_but_not_reported_fees():
    assert run("97640.00", FeeRule("Low", Decimal("0.01"))).match_status == "EXCEPTION"
    reported = run("97640.00", FeeRule("Low", Decimal("0.01")), fees="2000.00", tax="360.00")
    assert (reported.match_status, reported.diagnostic_type) == ("MATCHED", "FEE_DEDUCTION")


def test_default_behaviour_is_unchanged_without_a_profile():
    assert run("97640.00").diagnostic_type == "FEE_DEDUCTION"
    assert run("96640.00").diagnostic_type == "TDS_194O_DEDUCTION"
    assert run("97935.00").match_status == "EXCEPTION"


def test_tally_voucher_books_the_profile_fee_and_balances():
    bank, settlement = make("96935.00")
    profile = FeeProfile(rules=(FeeRule("Negotiated", Decimal("0.0175")),), gst_rate=GST)
    log = ReconciliationLog(
        bank_transaction=bank,
        rzp_settlement=settlement,
        match_status="MATCHED",
        diagnostic_type="TDS_194O_DEDUCTION",
    )
    debits, credit = build_voucher_lines(log, fee_profile=profile)
    assert is_balanced(debits, credit)
    assert Decimal("1750.00") in [amount for _, amount in debits]


def test_tally_voucher_keeps_the_standard_estimate_for_rows_matched_before_the_profile():
    bank, settlement = make("96640.00")
    profile = FeeProfile(rules=(FeeRule("Negotiated", Decimal("0.0175")),), gst_rate=GST)
    log = ReconciliationLog(
        bank_transaction=bank,
        rzp_settlement=settlement,
        match_status="MATCHED",
        diagnostic_type="TDS_194O_DEDUCTION",
    )
    debits, credit = build_voucher_lines(log, fee_profile=profile)
    assert is_balanced(debits, credit)
    assert Decimal("2000.00") in [amount for _, amount in debits]
