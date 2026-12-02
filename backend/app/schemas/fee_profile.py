"""Merchant fee profile schemas."""

from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator


def _no_float(value: Any) -> Any:
    if isinstance(value, float):
        raise ValueError("Float values are strictly forbidden for monetary fields; use Decimal, str, or int.")
    return value


class FeeRuleSchema(BaseModel):
    name: str = Field(min_length=1, max_length=60, pattern=r"^[A-Za-z0-9 ()%+._/-]+$")
    mdr_rate: Decimal = Field(ge=0, le=Decimal("0.10"), decimal_places=5, description="0.0175 means 1.75%")
    flat_fee: Decimal = Field(default=Decimal("0.00"), ge=0, le=Decimal("100000"), decimal_places=2)

    _strict = field_validator("mdr_rate", "flat_fee", mode="before")(_no_float)


class FeeProfileUpdate(BaseModel):
    rules: list[FeeRuleSchema] = Field(max_length=10, description="Checked in order. Empty removes the profile.")
    gst_rate: Decimal = Field(default=Decimal("0.18"), ge=0, le=Decimal("0.28"), decimal_places=4)
    apply_tds_194o: bool = True

    _strict = field_validator("gst_rate", mode="before")(_no_float)


class FeeProfileResponse(BaseModel):
    batch_id: str
    source: Literal["batch", "global", "default"]
    rules: list[FeeRuleSchema]
    gst_rate: Decimal
    apply_tds_194o: bool
