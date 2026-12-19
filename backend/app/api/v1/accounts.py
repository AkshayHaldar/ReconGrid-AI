"""Bank account management API."""

import re

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.models.bank_account import BankAccount
from app.models.reconciliation_log import ReconciliationBatch
from app.schemas.account import BankAccountCreate, BankAccountResponse
from app.schemas.common import ApiResponse

router = APIRouter(prefix="/accounts", tags=["Bank Accounts"])


@router.get("", response_model=ApiResponse[list[BankAccountResponse]])
async def list_accounts(db: AsyncSession = Depends(get_db)):
    rows = (await db.execute(select(BankAccount).where(BankAccount.is_active.is_(True)).order_by(BankAccount.is_default.desc(), BankAccount.name))).scalars().all()
    return ApiResponse.ok([BankAccountResponse.model_validate(row) for row in rows])


@router.post("", response_model=ApiResponse[BankAccountResponse], status_code=status.HTTP_201_CREATED)
async def create_account(payload: BankAccountCreate, db: AsyncSession = Depends(get_db)):
    if payload.batch_id.lower() == "all" or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}", payload.batch_id):
        raise HTTPException(status_code=422, detail="Invalid batch_id; use a concrete batch identifier.")
    batch_exists = await db.scalar(select(ReconciliationBatch.batch_id).where(ReconciliationBatch.batch_id == payload.batch_id))
    if batch_exists is None:
        raise HTTPException(status_code=404, detail="The requested reconciliation batch does not exist.")
    account = BankAccount(**payload.model_dump(), is_default=False, is_active=True)
    db.add(account)
    try:
        await db.flush()
    except IntegrityError as exc:
        raise HTTPException(status_code=409, detail="An account with this name already exists.") from exc
    return ApiResponse.ok(BankAccountResponse.model_validate(account))
