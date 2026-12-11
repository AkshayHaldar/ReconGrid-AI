"""Merchant fee profile ORM model."""

from decimal import Decimal
from typing import Any

from sqlalchemy import JSON, Boolean, Numeric, String
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base
from app.models.base import TimestampMixin, UUIDMixin

# Profile applied to every batch that has no profile of its own.
GLOBAL_PROFILE_ID = "__global__"


class MerchantFeeProfile(Base, UUIDMixin, TimestampMixin):
    __tablename__ = "merchant_fee_profiles"

    batch_id: Mapped[str] = mapped_column(String(64), unique=True, index=True, nullable=False)
    # Ordered list of {"name", "mdr_rate", "flat_fee"}; money and rates are stored as strings.
    rules: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list, nullable=False)
    gst_rate: Mapped[Decimal] = mapped_column(Numeric(5, 4), nullable=False)
    apply_tds_194o: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
