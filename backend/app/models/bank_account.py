"""Bank account ORM model."""

from __future__ import annotations

from sqlalchemy import Boolean, String
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base
from app.models.base import TimestampMixin, UUIDMixin


class BankAccount(Base, UUIDMixin, TimestampMixin):
    __tablename__ = "bank_accounts"

    name: Mapped[str] = mapped_column(String(128), unique=True, nullable=False)
    bank_name: Mapped[str] = mapped_column(String(128), nullable=False)
    account_number_last4: Mapped[str] = mapped_column(String(4), nullable=False)
    ifsc: Mapped[str | None] = mapped_column(String(11), nullable=True)
    is_default: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)

    transactions: Mapped[list["BankTransaction"]] = relationship("BankTransaction", back_populates="bank_account")
