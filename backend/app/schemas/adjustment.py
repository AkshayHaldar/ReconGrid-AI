"""Dispute webhooks and settlement-report adjustment rows, converted from paise to rupees."""

from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel, Field, field_validator

from app.utils.money import paise_to_rupees


def _utc(timestamp: int) -> datetime:
    try:
        return datetime.fromtimestamp(timestamp, UTC)
    except (OverflowError, OSError, ValueError) as error:
        raise ValueError("Timestamp is out of range") from error


class RazorpayDisputePayload(BaseModel):
    """Dispute entity of a signed `payment.dispute.*` webhook."""

    id: str = Field(min_length=1, max_length=64)
    payment_id: str = Field(min_length=1, max_length=64)
    currency: str = Field(pattern=r"^[A-Z]{3}$")
    amount: int = Field(strict=True, gt=0, lt=10**18)
    amount_deducted: int = Field(default=0, strict=True, ge=0, lt=10**18)
    status: str = Field(min_length=1, max_length=32)
    created_at: int = Field(strict=True, gt=0)
    settlement_id: str | None = Field(default=None, min_length=1, max_length=64)

    @field_validator("created_at")
    @classmethod
    def validate_timestamp(cls, value: int) -> int:
        _utc(value)
        return value

    def to_record(self, raw_payload: dict[str, Any]) -> dict[str, Any]:
        if self.currency != "INR":
            raise ValueError("ReconGrid stores only INR dispute amounts")
        return {
            "adjustment_id": self.id,
            "entity_id": self.payment_id,
            "settlement_id": self.settlement_id,
            "type": "dispute",
            # The deducted figure is what leaves the payout; until it is reported, the disputed amount is at risk.
            "amount": paise_to_rupees(self.amount_deducted or self.amount),
            "status": self.status,
            "created_at": _utc(self.created_at),
            "raw_payload": raw_payload,
        }


class RazorpayReportAdjustment(BaseModel):
    """An `adjustment` row of /v1/settlements/recon/combined."""

    entity_id: str = Field(min_length=1, max_length=64)
    settlement_id: str = Field(min_length=1, max_length=64)
    currency: str = Field(pattern=r"^[A-Z]{3}$")
    amount: int = Field(default=0, strict=True, gt=-(10**18), lt=10**18)
    debit: int = Field(default=0, strict=True, ge=0, lt=10**18)
    credit: int = Field(default=0, strict=True, ge=0, lt=10**18)
    created_at: int = Field(strict=True, gt=0)
    payment_id: str | None = Field(default=None, max_length=64)
    dispute_id: str | None = Field(default=None, max_length=64)

    @field_validator("created_at")
    @classmethod
    def validate_timestamp(cls, value: int) -> int:
        _utc(value)
        return value

    def to_record(self, raw_payload: dict[str, Any]) -> dict[str, Any]:
        if self.currency != "INR":
            raise ValueError("ReconGrid stores only INR adjustment amounts")
        # debit and credit carry the direction; a row with neither is a plain deduction of `amount`.
        paise = self.debit - self.credit if self.debit or self.credit else self.amount
        return {
            "adjustment_id": self.entity_id,
            "entity_id": self.payment_id or None,
            "settlement_id": self.settlement_id,
            "type": "dispute" if self.dispute_id else "adjustment",
            "amount": paise_to_rupees(paise),
            "status": "settled",
            "created_at": _utc(self.created_at),
            "raw_payload": raw_payload,
        }
