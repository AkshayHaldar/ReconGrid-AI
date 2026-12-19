"""Singleton database row used to serialize settlement claim selection."""

from datetime import datetime

from sqlalchemy import DateTime, String
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class SettlementClaimLock(Base):
    __tablename__ = "settlement_claim_locks"

    lock_key: Mapped[str] = mapped_column(String(32), primary_key=True)
    touched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
