"""Bank account API schemas."""

from pydantic import BaseModel, ConfigDict, Field


class BankAccountCreate(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    bank_name: str = Field(min_length=1, max_length=128)
    account_number_last4: str = Field(pattern=r"^\d{4}$")
    ifsc: str | None = Field(default=None, min_length=11, max_length=11)
    batch_id: str = Field(default="default", min_length=1, max_length=64)


class BankAccountResponse(BankAccountCreate):
    model_config = ConfigDict(from_attributes=True)
    id: str
    is_default: bool
    is_active: bool

