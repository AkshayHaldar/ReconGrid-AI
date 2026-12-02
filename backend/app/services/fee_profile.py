"""Deterministic merchant fee rules (percentage MDR, zero MDR, flat payout fee)."""

from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal

from app.models.merchant_fee_profile import MerchantFeeProfile
from app.utils.money import to_decimal

PAISA = Decimal("0.01")


@dataclass(frozen=True)
class FeeRule:
    name: str
    mdr_rate: Decimal
    flat_fee: Decimal = Decimal("0.00")


@dataclass(frozen=True)
class FeeProfile:
    rules: tuple[FeeRule, ...]
    gst_rate: Decimal
    apply_tds_194o: bool = True

    def charges(self, rule: FeeRule, gross: Decimal) -> tuple[Decimal, Decimal]:
        """(fee, GST on the fee) that `rule` takes from `gross`."""
        fee = (gross * rule.mdr_rate).quantize(PAISA, rounding=ROUND_HALF_UP) + rule.flat_fee
        return fee, (fee * self.gst_rate).quantize(PAISA, rounding=ROUND_HALF_UP)


def to_fee_profile(row: MerchantFeeProfile | None) -> FeeProfile | None:
    if row is None or not row.rules:
        return None
    return FeeProfile(
        rules=tuple(
            FeeRule(r["name"], Decimal(r["mdr_rate"]), to_decimal(r.get("flat_fee", "0"))) for r in row.rules
        ),
        gst_rate=Decimal(str(row.gst_rate)),
        apply_tds_194o=row.apply_tds_194o,
    )
