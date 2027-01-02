"""Adjustment conversion, storage rules and the diagnostics that use them."""

from datetime import UTC, datetime
from decimal import Decimal
from unittest.mock import AsyncMock

import pytest

from app.core.config import settings
from app.models.bank_transaction import BankTransaction
from app.models.razorpay_adjustment import RazorpayAdjustment
from app.models.razorpay_settlement import RazorpaySettlement
from app.repositories.adjustment_repo import AdjustmentRepository
from app.schemas.adjustment import RazorpayDisputePayload, RazorpayReportAdjustment
from app.services.deductions import SettlementDeductions, summarise_deductions
from app.services.diagnostics import DiagnosticsService
from app.services.razorpay_client import RazorpayClient

CREATED = 1_790_000_000


def dispute(**overrides):
    return {
        "id": "disp_1",
        "payment_id": "pay_1",
        "amount": 100000,
        "amount_deducted": 0,
        "currency": "INR",
        "status": "open",
        "created_at": CREATED,
        **overrides,
    }


def report_row(**overrides):
    return {
        "entity_id": "adj_1",
        "type": "adjustment",
        "settlement_id": "setl_1",
        "currency": "INR",
        "settled": True,
        "amount": 50005,
        "debit": 50005,
        "credit": 0,
        "created_at": CREATED,
        **overrides,
    }


def record(model, payload):
    return model.model_validate(payload).to_record(payload)


def settlement(status="processed"):
    return RazorpaySettlement(
        settlement_id="setl_1",
        amount=Decimal("97640.00"),
        gross_amount=Decimal("100000.00"),
        fees=Decimal("2000.00"),
        tax=Decimal("360.00"),
        status=status,
        settlement_created_at=datetime.now(UTC),
        raw_payload={},
    )


def credit(amount):
    return BankTransaction(amount=Decimal(amount), direction="CREDIT")


def test_paise_are_converted_exactly_and_signed_by_direction():
    assert record(RazorpayReportAdjustment, report_row())["amount"] == Decimal("500.05")
    returned = record(RazorpayReportAdjustment, report_row(debit=0, credit=50005))
    assert returned["amount"] == Decimal("-500.05")
    assert record(RazorpayDisputePayload, dispute(amount=100001))["amount"] == Decimal("1000.01")
    assert record(RazorpayDisputePayload, dispute(amount_deducted=40000))["amount"] == Decimal("400.00")


def test_foreign_currency_and_float_amounts_are_refused():
    with pytest.raises(ValueError):
        record(RazorpayDisputePayload, dispute(currency="USD"))
    with pytest.raises(ValueError):
        RazorpayDisputePayload.model_validate(dispute(amount=1000.5))


@pytest.mark.parametrize(
    ("bank", "deductions", "expected"),
    [
        (
            "96940.00",
            SettlementDeductions(dispute_total=Decimal("700.00"), dispute_ids=("disp_1",)),
            "DISPUTE_HOLDBACK",
        ),
        (
            "96940.00",
            SettlementDeductions(adjustment_total=Decimal("700.00"), adjustment_ids=("adj_1",)),
            "ADJUSTMENT_DEDUCTION",
        ),
        (
            "96440.00",
            SettlementDeductions(Decimal("700.00"), Decimal("500.00"), ("disp_1",), ("adj_1",)),
            "DISPUTE_HOLDBACK",
        ),
    ],
)
def test_shortfall_is_explained_by_stored_deductions(bank, deductions, expected):
    result = DiagnosticsService.evaluate_delta(credit(bank), settlement(), deductions=deductions)

    assert (result.diagnostic_type, result.match_status) == (expected, "MATCHED")
    assert result.delta_amount == Decimal("97640.00") - Decimal(bank)
    assert "setl_1" in result.diagnostic_note
    assert all(reference in result.diagnostic_note for reference in deductions.dispute_ids)


def test_dispute_on_top_of_a_refund_names_both():
    deductions = SettlementDeductions(dispute_total=Decimal("700.00"), dispute_ids=("disp_1",))

    result = DiagnosticsService.evaluate_delta(
        credit("96740.00"), settlement(), persisted_refund_total=Decimal("200.00"), deductions=deductions
    )

    assert result.diagnostic_type == "DISPUTE_HOLDBACK"
    assert result.delta_amount == Decimal("900.00")
    assert "refunds" in result.diagnostic_note


def test_refund_and_reversal_keep_precedence_and_unrelated_gaps_stay_unresolved():
    deductions = SettlementDeductions(dispute_total=Decimal("700.00"), dispute_ids=("disp_1",))
    refund_only = DiagnosticsService.evaluate_delta(
        credit("96940.00"), settlement(), persisted_refund_total=Decimal("700.00"), deductions=deductions
    )
    debit = BankTransaction(amount=Decimal("97640.00"), direction="DEBIT", description="DR/CHARGEBACK REVERSAL")
    reversal = DiagnosticsService.evaluate_delta(debit, settlement(), deductions=deductions)
    unrelated = DiagnosticsService.evaluate_delta(credit("90000.00"), settlement(), deductions=deductions)

    assert refund_only.diagnostic_type == "REFUND_ADJUSTED"
    assert reversal.diagnostic_type == "REVERSAL"
    assert unrelated.match_status == "EXCEPTION"


async def test_late_created_delivery_does_not_reopen_a_dispute_or_drop_its_link(db_session):
    repo = AdjustmentRepository(db_session)
    await repo.upsert(record(RazorpayDisputePayload, dispute(status="lost", settlement_id="setl_1")))
    stored = await repo.upsert(record(RazorpayDisputePayload, dispute(status="open", amount=5)))

    assert (stored.status, stored.amount, stored.settlement_id) == ("lost", Decimal("1000.00"), "setl_1")
    with pytest.raises(ValueError):
        await repo.upsert(record(RazorpayDisputePayload, dispute(payment_id="pay_other")))


async def test_report_row_replaces_the_webhook_row_of_the_same_dispute(db_session):
    repo = AdjustmentRepository(db_session)
    await repo.upsert(record(RazorpayDisputePayload, dispute()))
    await repo.upsert(record(RazorpayReportAdjustment, report_row(dispute_id="disp_1", debit=100000)))
    await repo.link_dispute("disp_1", "setl_1")

    deductions = (await repo.get_deductions({"setl_1"}))["setl_1"]

    assert deductions.dispute_total == Decimal("1000.00")
    assert deductions.dispute_ids == ("disp_1",)


async def test_sync_stores_only_settled_inr_adjustments_of_known_payouts(db_session, monkeypatch):
    monkeypatch.setattr(settings, "RAZORPAY_KEY_ID", "rzp_test_real_key")
    page = [
        report_row(),
        report_row(entity_id="adj_unsettled", settled=False),
        report_row(entity_id="adj_usd", currency="USD"),
        report_row(entity_id="adj_unknown", settlement_id="setl_other"),
        report_row(entity_id="rfnd_1", type="refund"),
    ]
    client = RazorpayClient(db_session)
    monkeypatch.setattr(client, "_fetch_refunds_page", AsyncMock(return_value=page))
    known = settlement()
    known.is_test_mode = settings.IS_TEST_MODE

    assert await client.sync_adjustments([known]) == {"setl_1"}

    rows = await AdjustmentRepository(db_session).list_for_settlements({"setl_1", "setl_other"})
    assert [(row.adjustment_id, row.amount) for row in rows] == [("adj_1", Decimal("500.05"))]


@pytest.mark.parametrize(
    ("status", "deducted", "expected"),
    [("won", 0, None), ("won", 40000, Decimal("400.00")), ("open", 0, Decimal("1000.00"))],
)
def test_a_won_dispute_counts_only_what_was_deducted(status, deducted, expected):
    payload = dispute(status=status, amount_deducted=deducted, settlement_id="setl_1")
    row = RazorpayAdjustment(**record(RazorpayDisputePayload, payload))

    summary = summarise_deductions([row])

    assert (summary["setl_1"].dispute_total if summary else None) == expected
