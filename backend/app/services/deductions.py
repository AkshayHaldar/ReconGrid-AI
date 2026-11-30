"""Adds up what was withheld from each payout, without counting one dispute twice."""

from collections.abc import Iterable
from dataclasses import dataclass
from decimal import Decimal

from app.models.razorpay_adjustment import RazorpayAdjustment

ZERO = Decimal("0.00")


@dataclass(frozen=True)
class SettlementDeductions:
    dispute_total: Decimal = ZERO
    adjustment_total: Decimal = ZERO
    dispute_ids: tuple[str, ...] = ()
    adjustment_ids: tuple[str, ...] = ()


def effective_rows(rows: Iterable[RazorpayAdjustment]) -> list[RazorpayAdjustment]:
    """The settlement report is authoritative: it replaces the webhook row of any dispute it mentions."""
    rows = list(rows)
    reported = {
        (row.settlement_id, row.raw_payload.get("dispute_id"))
        for row in rows
        if row.raw_payload.get("dispute_id")
    }
    return [row for row in rows if (row.settlement_id, row.adjustment_id) not in reported]


def _nothing_withheld(row: RazorpayAdjustment) -> bool:
    """A dispute the merchant won, with no deducted figure, took nothing out of a payout."""
    return row.type == "dispute" and row.status == "won" and not row.raw_payload.get("amount_deducted")


def summarise_deductions(rows: Iterable[RazorpayAdjustment]) -> dict[str, SettlementDeductions]:
    grouped: dict[str, list[RazorpayAdjustment]] = {}
    for row in effective_rows(rows):
        if row.settlement_id is not None and not _nothing_withheld(row):
            grouped.setdefault(row.settlement_id, []).append(row)
    summary = {}
    for settlement_id, items in grouped.items():
        disputes = [row for row in items if row.type == "dispute"]
        others = [row for row in items if row.type != "dispute"]
        summary[settlement_id] = SettlementDeductions(
            dispute_total=sum((row.amount for row in disputes), ZERO),
            adjustment_total=sum((row.amount for row in others), ZERO),
            dispute_ids=tuple(row.raw_payload.get("dispute_id") or row.adjustment_id for row in disputes),
            adjustment_ids=tuple(row.adjustment_id for row in others),
        )
    return summary
