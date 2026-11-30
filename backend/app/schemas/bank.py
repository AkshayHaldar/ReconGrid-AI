"""Bank transaction Pydantic schemas."""

from datetime import datetime
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class BankTransactionBase(BaseModel):
    date: datetime
    amount: Decimal = Field(..., decimal_places=2, max_digits=18)
    direction: Literal["CREDIT", "DEBIT"] = "CREDIT"
    utr: str | None = None
    description: str = ""
    raw_csv_row: dict[str, Any] = Field(default_factory=dict)

    @field_validator("amount", mode="before")
    @classmethod
    def validate_no_float(cls, v: Any) -> Any:
        if isinstance(v, float):
            raise ValueError("Float values are strictly forbidden for monetary fields; use Decimal, str, or int.")
        return v


class BankTransactionCreate(BankTransactionBase):
    batch_id: str = "default"
    row_hash: str


class BankTransactionResponse(BankTransactionBase):
    model_config = ConfigDict(from_attributes=True)

    id: str
    batch_id: str
    row_hash: str
    created_at: datetime


class StatementBalanceCheck(BaseModel):
    """Opening balance + credits - debits compared with the closing balance printed on the statement."""

    is_balanced: bool
    opening_balance: Decimal
    total_credits: Decimal
    total_debits: Decimal
    expected_closing_balance: Decimal
    closing_balance: Decimal
    difference: Decimal  # closing_balance - expected_closing_balance


class BankUploadResponse(BaseModel):
    batch_id: str
    filename: str
    total_rows_parsed: int
    inserted_count: int
    duplicate_count: int
    reconciled_immediately: int
    validation_errors: list[str] = Field(default_factory=list)
    # None when the statement has no usable balance column (also PDFs read line by line or by OCR).
    balance_check: StatementBalanceCheck | None = None
