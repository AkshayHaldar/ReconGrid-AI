"""Money Razorpay withheld from (or returned to) a payout outside fees, tax and refunds."""

from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import JSON, DateTime, Numeric, String
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base
from app.models.base import TimestampMixin, UUIDMixin


class RazorpayAdjustment(Base, UUIDMixin, TimestampMixin):
    """One settlement-report adjustment row, or one dispute reported by webhook.

    `amount` is signed: positive means the money was withheld from the merchant.
    `created_at` is the provider's creation time.
    """

    __tablename__ = "razorpay_adjustments"

    adjustment_id: Mapped[str] = mapped_column(String(64), unique=True, index=True, nullable=False)
    entity_id: Mapped[str | None] = mapped_column(String(64), index=True, nullable=True)  # payment it concerns
    settlement_id: Mapped[str | None] = mapped_column(String(64), index=True, nullable=True)
    type: Mapped[str] = mapped_column(String(16), nullable=False)  # adjustment | dispute
    amount: Mapped[Decimal] = mapped_column(Numeric(18, 2), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    raw_payload: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
