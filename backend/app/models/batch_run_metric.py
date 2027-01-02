"""BatchRunMetric ORM Model: the latest measured reconciliation run time of a batch."""

from decimal import Decimal

from sqlalchemy import Integer, Numeric, String
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base
from app.models.base import TimestampMixin


class BatchRunMetric(Base, TimestampMixin):
    """One row per batch, overwritten by every ``ReconciliationEngine.reconcile_batch`` run.

    It holds the wall-clock time and row count of the most recent run so the scorecard can report measured
    throughput instead of an estimate. It is not part of the audit chain.
    """

    __tablename__ = "batch_run_metrics"

    batch_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    processing_time_seconds: Mapped[Decimal] = mapped_column(Numeric(12, 4), nullable=False)
    rows_processed: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
