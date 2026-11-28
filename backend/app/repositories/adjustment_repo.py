"""Storage and per-settlement totals for adjustments and dispute holdbacks."""

from collections.abc import Sequence

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as postgres_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.razorpay_adjustment import RazorpayAdjustment
from app.services.deductions import SettlementDeductions, summarise_deductions

# A late "created" delivery must not reopen a dispute that has already moved on.
_STATUS_RANK = {"open": 0, "action_required": 1, "under_review": 1, "won": 2, "lost": 2, "closed": 2}


class AdjustmentRepository:
    def __init__(self, session: AsyncSession):
        self.session = session

    async def get(self, adjustment_id: str) -> RazorpayAdjustment | None:
        return await self.session.scalar(
            select(RazorpayAdjustment)
            .where(RazorpayAdjustment.adjustment_id == adjustment_id)
            .execution_options(populate_existing=True)
        )

    async def upsert(self, record: dict) -> RazorpayAdjustment:
        """One row per provider ID, whether it arrives by webhook or settlement report."""
        insert = postgres_insert if self.session.get_bind().dialect.name == "postgresql" else sqlite_insert
        await self.session.execute(
            insert(RazorpayAdjustment).values(**record).on_conflict_do_nothing(
                index_elements=[RazorpayAdjustment.adjustment_id]
            )
        )
        stored = await self.get(record["adjustment_id"])
        if stored is None:
            raise ValueError("Adjustment could not be stored")
        if record["entity_id"] and stored.entity_id and stored.entity_id != record["entity_id"]:
            raise ValueError("Adjustment conflicts with the stored payment ID")
        if _STATUS_RANK.get(record["status"], 0) >= _STATUS_RANK.get(stored.status, 0):
            stored.amount = record["amount"]
            stored.status = record["status"]
            stored.raw_payload = record["raw_payload"]
        # A settlement link, once reported, is never removed or moved.
        stored.settlement_id = stored.settlement_id or record["settlement_id"]
        stored.entity_id = stored.entity_id or record["entity_id"]
        await self.session.flush()
        return stored

    async def settlement_for_payment(self, payment_id: str) -> str | None:
        """The payout a settlement report already tied to this payment's adjustments, if only one."""
        ids = (
            await self.session.scalars(
                select(RazorpayAdjustment.settlement_id)
                .where(
                    RazorpayAdjustment.entity_id == payment_id,
                    RazorpayAdjustment.settlement_id.is_not(None),
                )
                .distinct()
            )
        ).all()
        return ids[0] if len(ids) == 1 else None

    async def link_dispute(self, dispute_id: str, settlement_id: str) -> None:
        stored = await self.get(dispute_id)
        if stored is not None and stored.settlement_id is None:
            stored.settlement_id = settlement_id
            await self.session.flush()

    async def list_for_settlements(self, settlement_ids: set[str]) -> Sequence[RazorpayAdjustment]:
        rows: list[RazorpayAdjustment] = []
        ids = sorted(settlement_ids)
        for start in range(0, len(ids), 500):
            result = await self.session.scalars(
                select(RazorpayAdjustment)
                .where(RazorpayAdjustment.settlement_id.in_(ids[start : start + 500]))
                .order_by(RazorpayAdjustment.created_at, RazorpayAdjustment.adjustment_id)
            )
            rows.extend(result.all())
        return rows

    async def get_deductions(self, settlement_ids: set[str]) -> dict[str, SettlementDeductions]:
        return summarise_deductions(await self.list_for_settlements(settlement_ids))
