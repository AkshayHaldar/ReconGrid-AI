"""Append-only HMAC-sealed reconciliation actor attribution."""

from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Index, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base
from app.models.base import TimestampMixin, UUIDMixin


class ReconciliationActorAttribution(Base, UUIDMixin, TimestampMixin):
    __tablename__ = "reconciliation_actor_attributions"
    __table_args__ = (
        UniqueConstraint("reconciliation_log_id", "sequence", name="uq_actor_attribution_sequence"),
        UniqueConstraint("idempotency_key", name="uq_actor_attribution_idempotency"),
        Index("ix_actor_attribution_log_sequence", "reconciliation_log_id", "sequence"),
    )

    reconciliation_log_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("reconciliation_logs.id", ondelete="RESTRICT"),
        nullable=False,
    )
    actor_id: Mapped[str] = mapped_column(String(255), nullable=False)
    acted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    action: Mapped[str] = mapped_column(String(32), nullable=False)
    sequence: Mapped[int] = mapped_column(Integer, nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(64), nullable=False)
    key_id: Mapped[str] = mapped_column(String(64), nullable=False)
    previous_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    entry_hash: Mapped[str] = mapped_column(String(64), nullable=False)


class ReconciliationAttributionCheckpoint(Base, UUIDMixin, TimestampMixin):
    __tablename__ = "reconciliation_attribution_checkpoints"
    __table_args__ = (
        UniqueConstraint("reconciliation_log_id", name="uq_actor_attribution_checkpoint_log"),
    )

    reconciliation_log_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("reconciliation_logs.id", ondelete="RESTRICT"),
        nullable=False,
    )
    event_count: Mapped[int] = mapped_column(Integer, nullable=False)
    latest_entry_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    key_id: Mapped[str] = mapped_column(String(64), nullable=False)
    reconciliation_entry_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    entry_hash: Mapped[str] = mapped_column(String(64), nullable=False)
