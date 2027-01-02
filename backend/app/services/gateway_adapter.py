"""Shared interface for payment gateway connectors.

Every gateway (Razorpay today; Stripe, Cashfree, PayU and Pine Labs on the roadmap) hands the rest of
the system the same normalized shapes, so money handling and idempotency rules live in one place:

* amounts are ``Decimal`` rupees quantized to two places with ``ROUND_HALF_UP``, never floats;
* a webhook delivery has a stable ``event_id``, the key the ledger uses to ignore duplicates;
* webhook signatures are verified on the raw body before anything is parsed.
"""

from dataclasses import dataclass, field
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Protocol, runtime_checkable

_CENT = Decimal("0.01")


def normalize_amount(value: Decimal | int | str) -> Decimal:
    """Quantize a rupee amount to Decimal(18,2) with ROUND_HALF_UP. Floats are refused."""
    if isinstance(value, bool) or isinstance(value, float):
        raise TypeError("Monetary amounts must be Decimal, int or str, never float or bool.")
    return Decimal(value).quantize(_CENT, rounding=ROUND_HALF_UP)


class WebhookParseError(ValueError):
    """A signed webhook body that is not a valid event for this gateway."""


@dataclass(frozen=True)
class NormalizedSettlement:
    """One payout from a gateway, in the shape ``SettlementRepository.upsert_settlement`` stores."""

    gateway_name: str
    settlement_id: str
    amount: Decimal  # Net amount credited to the bank account
    gross_amount: Decimal
    fees: Decimal
    tax: Decimal
    utr: str | None
    status: str
    settlement_created_at: datetime
    raw_payload: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        for name in ("amount", "gross_amount", "fees", "tax"):
            object.__setattr__(self, name, normalize_amount(getattr(self, name)))

    def to_record(self, *, is_test_mode: bool) -> dict[str, Any]:
        """Column values for the settlements table."""
        return {
            "gateway_name": self.gateway_name,
            "settlement_id": self.settlement_id,
            "amount": self.amount,
            "gross_amount": self.gross_amount,
            "fees": self.fees,
            "tax": self.tax,
            "utr": self.utr,
            "status": self.status,
            "settlement_created_at": self.settlement_created_at,
            "raw_payload": self.raw_payload,
            "is_test_mode": is_test_mode,
        }


@dataclass(frozen=True)
class WebhookEvent:
    """A verified webhook delivery. ``settlement`` is set for events that carry a payout."""

    gateway_name: str
    event_id: str
    event_type: str
    settlement: NormalizedSettlement | None = None
    payload: dict[str, Any] = field(default_factory=dict)


@runtime_checkable
class GatewayAdapter(Protocol):
    """What a payment gateway connector provides to the sync and webhook code."""

    gateway_name: str

    async def fetch_settlements(self, count_limit: int = 100) -> list[NormalizedSettlement]:
        """Pull up to ``count_limit`` payouts from the gateway as normalized records."""
        ...

    def verify_webhook(self, raw_body: bytes, signature: str) -> bool:
        """Check the delivery signature against the raw request body in constant time."""
        ...

    def parse_webhook_event(self, raw_body: bytes) -> WebhookEvent:
        """Parse a verified body. Raises ``WebhookParseError`` when it is not a valid event."""
        ...
