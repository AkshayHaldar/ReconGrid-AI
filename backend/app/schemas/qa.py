"""Settlement Q&A Agent schemas."""

from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

QaText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]


class MessageHistoryItem(BaseModel):
    role: Literal["user", "assistant"]
    content: QaText


class QaAskRequest(BaseModel):
    query: QaText
    context_record_id: str | None = Field(default=None, max_length=36)
    history: list[MessageHistoryItem] | None = Field(default=None, max_length=20)
    batch_id: str = "default"


class QaAskResponse(BaseModel):
    query: str
    answer: str
    source_record_id: str | None = None
    source_settlement_id: str | None = None
    source_bank_utr: str | None = None
    guardrail_rejected: bool = False
    retrieved_data: dict[str, Any] | None = None
    asked_at: datetime


class QaHistoryItem(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    query_text: str
    final_response: str
    reconciliation_log_id: str | None = None
    guardrail_rejected: bool
    asked_at: datetime
