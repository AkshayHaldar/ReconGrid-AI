"""Fee and tax waterfall of a batch: gross volume down to the money that reached the bank.

The deductions come from `settlement_amounts`, the same reading of each settlement the tax schedule
uses, summed once per distinct settlement. The bank side is the credits minus debits of the ledger rows
linked to those settlements. Rows without a settlement are reported next to it, never mixed in, so
net bank inflow + unlinked bank inflow is the batch's net ingested amount. All math is Decimal.
"""

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal
from typing import Literal

from app.models.reconciliation_log import ReconciliationLog
from app.services.tax_schedule import PAISE, ZERO, SettlementAmounts, settlement_amounts
from app.utils.money import to_decimal

# The dashboard's waterfall cards. Each also filters the ledger to the rows behind its count and total.
WaterfallStage = Literal["GROSS", "MDR_FEE", "GST_TAX", "TDS_194O", "REFUNDS", "NET_CREDIT"]

# Whether a card counts the rows linked to a settlement with these figures. Gross and net bank inflow
# take every linked row, whatever its match status; a deduction takes the rows whose settlement has it.
STAGE_ROWS: dict[WaterfallStage, Callable[[SettlementAmounts], bool]] = {
    "GROSS": lambda amounts: True,
    "MDR_FEE": lambda amounts: amounts.fees != ZERO,
    "GST_TAX": lambda amounts: amounts.gst != ZERO,
    "TDS_194O": lambda amounts: amounts.actual_tds != ZERO,
    "REFUNDS": lambda amounts: amounts.refunds != ZERO,
    "NET_CREDIT": lambda amounts: True,
}


@dataclass
class WaterfallCounts:
    """Ledger rows behind each stage: rows whose settlement carries that figure."""

    gross_volume: int = 0
    mdr_fees: int = 0
    gst_on_fees: int = 0
    tds_194o: int = 0
    refund_deductions: int = 0
    net_bank_inflow: int = 0


@dataclass
class WaterfallShares:
    """Each figure as a percentage of gross volume, so the client does no arithmetic."""

    mdr_fees: Decimal = ZERO
    gst_on_fees: Decimal = ZERO
    tds_194o: Decimal = ZERO
    refund_deductions: Decimal = ZERO
    net_bank_inflow: Decimal = ZERO


@dataclass
class FeeWaterfall:
    batch_id: str
    total_records: int = 0
    settlement_count: int = 0
    gross_volume: Decimal = ZERO
    mdr_fees: Decimal = ZERO
    gst_on_fees: Decimal = ZERO
    tds_194o: Decimal = ZERO
    refund_deductions: Decimal = ZERO
    # gross_volume less the four deductions: what the gateway figures say the bank should have received.
    expected_net_inflow: Decimal = ZERO
    net_bank_inflow: Decimal = ZERO
    # expected_net_inflow - net_bank_inflow. Positive means the bank received less than expected.
    variance: Decimal = ZERO
    is_in_balance: bool = False
    unresolved_records: int = 0
    unlinked_records: int = 0
    unlinked_bank_inflow: Decimal = ZERO
    stage_counts: WaterfallCounts = field(default_factory=WaterfallCounts)
    share_of_gross: WaterfallShares = field(default_factory=WaterfallShares)


def _is_resolved(log: ReconciliationLog) -> bool:
    """The dashboard trial balance's rule for a row that needs no further action."""
    return (
        log.match_status == "MATCHED"
        or (log.match_status == "SUGGESTED" and log.human_action == "APPROVED")
        or (log.match_status == "CONFLICT" and log.human_action == "RESOLVED")
    )


def _share(amount: Decimal, gross: Decimal) -> Decimal:
    if gross <= ZERO:
        return ZERO
    return (amount * 100 / gross).quantize(PAISE, rounding=ROUND_HALF_UP)


def build_fee_waterfall(
    batch_id: str,
    logs: Iterable[ReconciliationLog],
    *,
    refund_totals: Mapping[str, Decimal] | None = None,
) -> FeeWaterfall:
    """Builds the waterfall from every active log of the batch."""
    result = FeeWaterfall(batch_id=batch_id)
    counts = result.stage_counts
    settlements: dict[str, SettlementAmounts] = {}

    for log in logs:
        result.total_records += 1
        if not _is_resolved(log):
            result.unresolved_records += 1

        bank = log.bank_transaction
        amount = to_decimal(bank.amount)
        signed = -amount if bank.direction.upper() == "DEBIT" else amount

        legs = log.settlements
        if not legs:
            result.unlinked_records += 1
            result.unlinked_bank_inflow += signed
            continue

        row_amounts = []
        for setl in legs:  # a batched bank credit settles several payouts
            amounts = settlements.get(setl.id)
            if amounts is None:
                # Two rows can claim one settlement (a conflict); its figures are still counted once.
                amounts = settlements[setl.id] = settlement_amounts(setl, refund_totals)
                result.gross_volume += amounts.gross
                result.mdr_fees += amounts.fees
                result.gst_on_fees += amounts.gst
                result.tds_194o += amounts.actual_tds
                result.refund_deductions += amounts.refunds
            row_amounts.append(amounts)

        result.net_bank_inflow += signed
        counts.gross_volume += any(STAGE_ROWS["GROSS"](a) for a in row_amounts)
        counts.mdr_fees += any(STAGE_ROWS["MDR_FEE"](a) for a in row_amounts)
        counts.gst_on_fees += any(STAGE_ROWS["GST_TAX"](a) for a in row_amounts)
        counts.tds_194o += any(STAGE_ROWS["TDS_194O"](a) for a in row_amounts)
        counts.refund_deductions += any(STAGE_ROWS["REFUNDS"](a) for a in row_amounts)
        counts.net_bank_inflow += any(STAGE_ROWS["NET_CREDIT"](a) for a in row_amounts)

    result.settlement_count = len(settlements)
    result.expected_net_inflow = (
        result.gross_volume - result.mdr_fees - result.gst_on_fees - result.tds_194o - result.refund_deductions
    )
    result.variance = result.expected_net_inflow - result.net_bank_inflow
    result.is_in_balance = (
        result.total_records > 0
        and result.unresolved_records == 0
        and result.unlinked_records == 0
        and result.variance == ZERO
    )
    gross = result.gross_volume
    result.share_of_gross = WaterfallShares(
        mdr_fees=_share(result.mdr_fees, gross),
        gst_on_fees=_share(result.gst_on_fees, gross),
        tds_194o=_share(result.tds_194o, gross),
        refund_deductions=_share(result.refund_deductions, gross),
        net_bank_inflow=_share(result.net_bank_inflow, gross),
    )
    return result


def stage_settlement_ids(
    stage: WaterfallStage,
    logs: Iterable[ReconciliationLog],
    *,
    refund_totals: Mapping[str, Decimal] | None = None,
) -> set[str]:
    """DB ids of the settlements whose ledger rows make up `stage`'s count and total in the waterfall."""
    counted = STAGE_ROWS[stage]
    seen: set[str] = set()
    ids: set[str] = set()
    for setl in (setl for log in logs for setl in log.settlements):
        if setl.id in seen:
            continue
        seen.add(setl.id)
        if counted(settlement_amounts(setl, refund_totals)):
            ids.add(setl.id)
    return ids
