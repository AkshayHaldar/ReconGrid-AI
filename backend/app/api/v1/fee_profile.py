"""Merchant fee profile API routes."""

from fastapi import APIRouter, Depends, Path
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.database import get_db
from app.core.locks import lock_batch
from app.models.merchant_fee_profile import GLOBAL_PROFILE_ID
from app.repositories.fee_profile_repo import FeeProfileRepository
from app.schemas.common import ApiResponse
from app.schemas.fee_profile import FeeProfileResponse, FeeProfileUpdate, FeeRuleSchema

router = APIRouter(prefix="/reconciliation", tags=["Merchant Fee Profiles"])

BatchId = Path(..., min_length=1, max_length=64)


async def _effective(repo: FeeProfileRepository, batch_id: str) -> FeeProfileResponse:
    row = await repo.get_effective(batch_id)
    if row is None:
        return FeeProfileResponse(
            batch_id=batch_id,
            source="default",
            rules=[FeeRuleSchema(name="Standard", mdr_rate=settings.DEFAULT_MDR_RATE)],
            gst_rate=settings.GST_RATE,
            apply_tds_194o=True,
        )
    return FeeProfileResponse(
        batch_id=batch_id,
        source="global" if row.batch_id == GLOBAL_PROFILE_ID else "batch",
        rules=[FeeRuleSchema.model_validate(rule) for rule in row.rules],
        gst_rate=row.gst_rate,
        apply_tds_194o=row.apply_tds_194o,
    )


@router.get("/{batch_id}/fee-profile", response_model=ApiResponse[FeeProfileResponse])
async def get_fee_profile(batch_id: str = BatchId, db: AsyncSession = Depends(get_db)):
    """The fee rules used for this batch and where they come from."""
    return ApiResponse.ok(await _effective(FeeProfileRepository(db), batch_id))


@router.put("/{batch_id}/fee-profile", response_model=ApiResponse[FeeProfileResponse])
async def put_fee_profile(update: FeeProfileUpdate, batch_id: str = BatchId, db: AsyncSession = Depends(get_db)):
    """Replaces the batch's fee rules. Use batch `__global__` for the fallback profile."""
    # Two first-time saves would otherwise both insert a row for the batch.
    await lock_batch(db, batch_id)
    repo = FeeProfileRepository(db)
    if not update.rules:
        await repo.remove(batch_id)
    else:
        await repo.save(
            batch_id,
            rules=[rule.model_dump(mode="json") for rule in update.rules],
            gst_rate=update.gst_rate,
            apply_tds_194o=update.apply_tds_194o,
        )
    return ApiResponse.ok(await _effective(repo, batch_id))
