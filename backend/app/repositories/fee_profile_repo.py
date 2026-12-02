"""Merchant fee profile repository."""

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.merchant_fee_profile import GLOBAL_PROFILE_ID, MerchantFeeProfile


class FeeProfileRepository:
    def __init__(self, session: AsyncSession):
        self.session = session

    async def get(self, batch_id: str) -> MerchantFeeProfile | None:
        stmt = select(MerchantFeeProfile).where(MerchantFeeProfile.batch_id == batch_id)
        return (await self.session.execute(stmt)).scalar_one_or_none()

    async def get_effective(self, batch_id: str) -> MerchantFeeProfile | None:
        """The batch's own profile, otherwise the global one, otherwise None (built-in defaults)."""
        return await self.get(batch_id) or await self.get(GLOBAL_PROFILE_ID)

    async def save(self, batch_id: str, **fields) -> MerchantFeeProfile:
        row = await self.get(batch_id)
        if row is None:
            row = MerchantFeeProfile(batch_id=batch_id, **fields)
            self.session.add(row)
        else:
            for key, value in fields.items():
                setattr(row, key, value)
        await self.session.flush()
        return row

    async def remove(self, batch_id: str) -> None:
        await self.session.execute(delete(MerchantFeeProfile).where(MerchantFeeProfile.batch_id == batch_id))
        await self.session.flush()
