"""ReconciliationLogSettlement ORM Model: every payout behind one batched bank credit."""

from sqlalchemy import ForeignKey, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base
from app.models.base import TimestampMixin, UUIDMixin


class ReconciliationLogSettlement(Base, UUIDMixin, TimestampMixin):
    """One payout of a ``BATCHED_SETTLEMENT`` log (Tier 3b: one bank credit for 2 or 3 payouts).

    ``ReconciliationLog.rzp_settlement_id`` keeps pointing at the first payout (``position`` 0) so older
    readers and the audit seal are unchanged. Rows here are not audited fields: they are written once, in
    the same flush as their log, and carried over to the successor when a person decides on the log.
    A log without rows here is a plain one-to-one match.
    """

    __tablename__ = "reconciliation_log_settlements"
    __table_args__ = (UniqueConstraint("reconciliation_log_id", "rzp_settlement_id", name="uq_log_settlement"),)

    reconciliation_log_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("reconciliation_logs.id", ondelete="CASCADE"), index=True, nullable=False
    )
    rzp_settlement_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("razorpay_settlements.id", ondelete="CASCADE"), index=True, nullable=False
    )
    position: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    settlement: Mapped["RazorpaySettlement"] = relationship("RazorpaySettlement", lazy="joined")
