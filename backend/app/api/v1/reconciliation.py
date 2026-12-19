"""Reconciliation Ledger and Approval API Routes."""

import csv
import inspect
import io
import json
import re
from collections.abc import AsyncGenerator, AsyncIterator, Iterable, Sequence
from contextlib import asynccontextmanager
from dataclasses import asdict
from datetime import date, datetime
from decimal import Decimal
from typing import Literal, cast

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request, Response, status
from fastapi.responses import StreamingResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.database import async_session_factory, get_db
from app.core.locks import lock_batch
from app.models.reconciliation_log import ReconciliationLog
from app.repositories.adjustment_repo import AdjustmentRepository
from app.repositories.reconciliation_repo import ReconciliationRepository, StaleDecisionError
from app.repositories.settlement_repo import SettlementRepository
from app.schemas.common import ApiResponse
from app.schemas.reconciliation import (
    ActionRequest,
    BatchApproveRequest,
    BatchApproveResponse,
    BatchLockStatus,
    ConflictResolveRequest,
    FeeWaterfallResponse,
    LockBatchRequest,
    ReconciliationRecordItem,
    ReconciliationRecordListResponse,
    ReconciliationStatusResponse,
    ScorecardResponse,
    SettlementAdjustmentItem,
)
from app.services.batch_lock import (
    evaluate_preflight,
    guard_batch_unlocked,
    guard_record_unlocked,
)
from app.services.batch_lock import (
    lock_batch as sign_off_batch,
)
from app.services.deductions import effective_rows
from app.services.diagnostics import DiagnosticsService
from app.services.export_service import XLSX_MEDIA_TYPE, build_reconciliation_workbook
from app.services.reconciliation import build_audit_certificate, verify_batch_audit_chain
from app.services.tally_export import (
    BANK_LEDGER,
    CLEARING_LEDGER,
    GATEWAY_CHARGES_LEDGER,
    INPUT_GST_LEDGER,
    build_tally_xml,
)
from app.services.tax_schedule import TaxSchedule, tax_schedule_csv_rows
from app.services.waterfall import WaterfallStage, build_fee_waterfall, stage_settlement_ids
from app.utils.money import to_decimal

router = APIRouter(prefix="/reconciliation", tags=["Reconciliation Ledger"])


def _csv_text(value: str | None) -> str:
    """Keep exported text literal when spreadsheet apps interpret CSV cells."""
    text = value or ""
    if text and (text[0] in "=+-@\t\r\n" or text.lstrip(" \t\r\n\v\f\ufeff").startswith(("=", "+", "-", "@"))):
        return "'" + text
    return text


def _map_log_to_item(log: ReconciliationLog) -> ReconciliationRecordItem:
    """Helper to map a DB ReconciliationLog to API response schema."""
    bank = log.bank_transaction
    rzp = log.rzp_settlement

    return ReconciliationRecordItem(
        id=log.id,
        batch_id=log.batch_id,
        bank_tx_id=log.bank_tx_id,
        date=bank.date if bank else log.matched_at,
        bank_utr=bank.utr if bank else None,
        bank_description=bank.description if bank else "",
        bank_amount=to_decimal(bank.amount) if bank else to_decimal(0),
        bank_direction=bank.direction if bank else "CREDIT",
        rzp_settlement_db_id=rzp.id if rzp else None,
        rzp_settlement_id=rzp.settlement_id if rzp else None,
        rzp_amount=to_decimal(rzp.amount) if rzp else None,
        rzp_gross_amount=to_decimal(rzp.gross_amount) if rzp else None,
        rzp_fees=to_decimal(rzp.fees) if rzp else None,
        rzp_tax=to_decimal(rzp.tax) if rzp else None,
        rzp_utr=rzp.utr if rzp else None,
        match_status=log.match_status,  # type: ignore
        match_tier=log.match_tier,  # type: ignore
        confidence_score=log.confidence_score,
        delta_amount=to_decimal(log.delta_amount),
        diagnostic_type=log.diagnostic_type,  # type: ignore
        diagnostic_note=log.diagnostic_note,
        matched_at=log.matched_at,
        human_action=log.human_action,
        raw_csv_row=bank.raw_csv_row if bank else None,
        raw_rzp_payload=rzp.raw_payload if rzp else None,
    )


@router.get("/{batch_id}/status", response_model=ApiResponse[ReconciliationStatusResponse])
async def get_batch_status(
    batch_id: str = "default",
    account_id: str | None = Query(default=None, max_length=36),
    db: AsyncSession = Depends(get_db),
):
    """Returns aggregated summary metrics for the dashboard summary cards."""
    repo = ReconciliationRepository(db)
    summary = await repo.get_summary_metrics(batch_id, account_id)
    batch = await repo.get_batch(batch_id)
    if batch is not None and batch.is_locked:
        summary.update(is_locked=True, locked_at=batch.locked_at, locked_by=batch.locked_by, lock_note=batch.lock_note)
    return ApiResponse.ok(ReconciliationStatusResponse(**summary))


def _lock_status(batch_id: str, batch) -> BatchLockStatus:
    return BatchLockStatus(
        batch_id=batch_id,
        is_locked=True,
        locked_at=batch.locked_at,
        locked_by=batch.locked_by,
        lock_note=batch.lock_note,
        closing_totals=batch.closing_totals,
    )


@router.get("/{batch_id}/lock", response_model=ApiResponse[BatchLockStatus])
async def get_batch_lock(
    batch_id: str = Path(..., max_length=64),
    db: AsyncSession = Depends(get_db),
):
    """Sign-off record for a locked batch, or the live pre-flight checklist for an open one."""
    repo = ReconciliationRepository(db)
    batch = await repo.get_batch(batch_id)
    if batch is not None and batch.is_locked:
        return ApiResponse.ok(_lock_status(batch_id, batch))
    preflight = evaluate_preflight(await repo.get_summary_metrics(batch_id))
    return ApiResponse.ok(BatchLockStatus(batch_id=batch_id, is_locked=False, preflight=preflight))


@router.post("/{batch_id}/lock", response_model=ApiResponse[BatchLockStatus])
async def lock_reconciliation_batch(
    lock_req: LockBatchRequest,
    batch_id: str = Path(..., max_length=64),
    db: AsyncSession = Depends(get_db),
):
    """Close and sign off a period: runs the pre-flight checks, then makes the batch read-only.

    422 PREFLIGHT_FAILED when conflicts, pending items or a non-zero trial balance remain,
    409 BATCH_ALREADY_LOCKED when the period was already closed.
    """
    if batch_id == "all":
        raise HTTPException(status_code=400, detail="The consolidated scope is read-only and cannot be locked.")
    batch = await sign_off_batch(ReconciliationRepository(db), batch_id, lock_req.locked_by, lock_req.lock_note)
    return ApiResponse.ok(_lock_status(batch_id, batch))


@router.get("/{batch_id}/scorecard", response_model=ApiResponse[ScorecardResponse])
async def get_batch_scorecard(
    batch_id: str = "default",
    account_id: str | None = Query(default=None, max_length=36),
    db: AsyncSession = Depends(get_db),
):
    """Returns audit-grade scorecard metrics with separate Tier 0/1/2/3 breakdown,

    measured throughput (rows/sec), zero-float Decimal math, and complete unfiltered exception list.
    """
    repo = ReconciliationRepository(db)
    scorecard = await repo.get_scorecard_metrics(batch_id, account_id=account_id)
    return ApiResponse.ok(ScorecardResponse(**scorecard))


@router.get("/{batch_id}/verify-audit-chain")
async def verify_audit_chain(
    batch_id: str = "default",
    db: AsyncSession = Depends(get_db),
):
    """Recomputes the SHA-256 audit chain of the batch and reports the first tampered or missing row, if any."""
    repo = ReconciliationRepository(db)
    if batch_id == "all":
        results = {concrete_batch: asdict(await verify_batch_audit_chain(repo, concrete_batch)) for concrete_batch in await repo.get_concrete_batch_ids()}
        return ApiResponse.ok({"batch_id": "all", "batches": results})
    result = await verify_batch_audit_chain(repo, batch_id)
    return ApiResponse.ok(asdict(result))


@router.get("/{batch_id}/audit-certificate")
async def export_audit_certificate(
    batch_id: str = "default",
    db: AsyncSession = Depends(get_db),
):
    """Downloads a JSON Audit Compliance Certificate for one concrete batch."""
    if batch_id == "all":
        raise HTTPException(status_code=400, detail="Audit certificates require a concrete batch; chains are never combined.")
    result = await verify_batch_audit_chain(ReconciliationRepository(db), batch_id)
    certificate = build_audit_certificate(batch_id, result, settings.AUDIT_SIGNING_KEY)
    safe_name = re.sub(r"[^A-Za-z0-9_.-]", "_", batch_id)
    return Response(
        content=json.dumps(certificate, indent=2),
        media_type="application/json",
        headers={"Content-Disposition": f"attachment; filename=recongrid_audit_certificate_{safe_name}.json"},
    )


@router.get("/{batch_id}/records", response_model=ApiResponse[ReconciliationRecordListResponse])
async def get_reconciliation_records(
    batch_id: str = "default",
    status: str = Query(
        default="ALL", description="Filter by MATCHED, SUGGESTED, CONFLICT, EXCEPTION, PENDING_SETTLEMENT_DATA, or ALL"
    ),
    q: str = Query(default="", description="Search query across UTR, descriptor, or settlement ID"),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=1, le=200),
    cursor: str | None = Query(default=None, max_length=2048),
    limit: int | None = Query(default=None, ge=1, le=200),
    diagnostic: str = Query(default="ALL", max_length=64),
    sort: Literal["date", "bank_amount", "rzp_amount", "delta_amount", "bank_utr"] = "date",
    direction: Literal["asc", "desc"] = "desc",
    anchor_id: str | None = Query(default=None, max_length=36),
    settlement_id: str = Query(default="", max_length=36),
    account_id: str | None = Query(default=None, max_length=36),
    from_date: str | None = Query(
        default=None, pattern=r"^\d{4}-\d{2}-\d{2}$", description="Filter from date (YYYY-MM-DD) in IST"
    ),
    to_date: str | None = Query(
        default=None, pattern=r"^\d{4}-\d{2}-\d{2}$", description="Filter to date (YYYY-MM-DD) in IST"
    ),
    waterfall_stage: WaterfallStage | None = Query(
        default=None, description="Only the rows behind one card of the batch's fee waterfall (its count and total)"
    ),
    db: AsyncSession = Depends(get_db),
):
    """Returns filtered, paginated reconciliation records for the ledger table."""
    # Validate before either pagination path; regex alone accepts February 31.
    for value in (from_date, to_date):
        if value is not None:
            try:
                date.fromisoformat(value)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail="Invalid calendar date; use YYYY-MM-DD.") from exc
    if from_date and to_date and from_date > to_date:
        raise HTTPException(status_code=400, detail="Start date must not be after end date.")
    stage_settlements = None
    if waterfall_stage is not None:
        # The same full-batch reading the waterfall endpoint counts from, so the rows match its figures.
        batch_logs, refund_totals = await _logs_and_refund_totals(db, batch_id, account_id)
        stage_settlements = stage_settlement_ids(waterfall_stage, batch_logs, refund_totals=refund_totals)
    repo = ReconciliationRepository(db)
    next_cursor, has_more = None, False
    if limit is not None or cursor is not None or anchor_id is not None:
        try:
            logs, total_count, next_cursor, has_more = await repo.get_log_window(
                batch_id,
                status,
                q,
                diagnostic,
                sort,
                direction,
                limit or page_size,
                cursor,
                anchor_id,
                settlement_id,
                from_date,
                to_date,
                waterfall_stage=waterfall_stage or "",
                stage_settlement_ids=stage_settlements,
                account_id=account_id,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
    else:
        logs, total_count = await repo.get_active_logs(
            batch_id=batch_id,
            status_filter=status,
            search=q,
            page=page,
            page_size=page_size,
            from_date=from_date,
            to_date=to_date,
            settlement_ids=stage_settlements,
            account_id=account_id,
        )
    records = [_map_log_to_item(l) for l in logs]
    settlement_ids = {r.rzp_settlement_id for r in records if r.rzp_settlement_id}
    if settlement_ids:
        adjustments: dict[str, list[SettlementAdjustmentItem]] = {}
        for row in effective_rows(await AdjustmentRepository(db).list_for_settlements(settlement_ids)):
            adjustments.setdefault(row.settlement_id or "", []).append(
                SettlementAdjustmentItem(
                    adjustment_id=row.adjustment_id,
                    type=row.type,
                    amount=to_decimal(row.amount),
                    status=row.status,
                    payment_id=row.entity_id,
                )
            )
        for record in records:
            record.rzp_adjustments = adjustments.get(record.rzp_settlement_id or "", [])

    return ApiResponse.ok(
        ReconciliationRecordListResponse(
            batch_id=batch_id,
            records=records,
            total_count=total_count,
            page=page,
            page_size=limit or page_size,
            next_cursor=next_cursor,
            has_more=has_more,
        )
    )


async def _active_decision(repo: ReconciliationRepository, record_id: str) -> ReconciliationLog:
    batch_id = await repo.session.scalar(select(ReconciliationLog.batch_id).where(ReconciliationLog.id == record_id))
    if batch_id is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Record not found")
    # Match the ingestion and webhook lock order before loading the active row.
    await lock_batch(repo.session, batch_id)
    await repo.lock_human_decisions(batch_id)
    latest = await repo.get_by_id(record_id)
    if latest is None or latest.superseded:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This record was replaced by a newer reconciliation run or decision. Refresh the ledger and retry.",
        )
    return latest


async def _append_decision(
    repo: ReconciliationRepository,
    log: ReconciliationLog,
    *,
    displaced: list[tuple[ReconciliationLog, dict[str, object]]] | None = None,
    **changes: object,
) -> ApiResponse[ReconciliationRecordItem]:
    try:
        successors = await repo.append_decisions([(log, changes), *(displaced or [])])
    except StaleDecisionError as error:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail="Record changed. Refresh the ledger."
        ) from error
    successor = await repo.get_by_id(successors[0].id)
    assert successor is not None
    return ApiResponse.ok(_map_log_to_item(successor))


@router.post(
    "/records/{record_id}/approve",
    response_model=ApiResponse[ReconciliationRecordItem],
    dependencies=[Depends(guard_record_unlocked)],
)
async def approve_suggested_match(
    record_id: str,
    action_req: ActionRequest = ActionRequest(),
    db: AsyncSession = Depends(get_db),
):
    """Single-click human approval for a SUGGESTED match."""
    repo = ReconciliationRepository(db)
    await repo.lock_claim_mutation()
    log = await _active_decision(repo, record_id)
    if log.match_status != "SUGGESTED":
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Only suggestions can be approved.")
    if log.rzp_settlement_id and await repo.has_other_settlement_claim(
        log, log.rzp_settlement_id, include_suggestions=True
    ):
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Another record claims the same settlement.")
    return await _append_decision(
        repo,
        log,
        match_status="MATCHED",
        human_action="APPROVED",
        diagnostic_note=f"{log.diagnostic_note} [Approved by CA{': ' + action_req.note if action_req.note else ''}]",
    )


@router.post(
    "/{batch_id}/batch-approve",
    response_model=ApiResponse[BatchApproveResponse],
    dependencies=[Depends(guard_batch_unlocked)],
)
async def batch_approve_suggested_matches(
    batch_id: str,
    request: BatchApproveRequest,
    account_id: str | None = Query(default=None, max_length=36),
    db: AsyncSession = Depends(get_db),
):
    """Append approvals for high-confidence suggestions without competing settlement claims."""
    if batch_id == "all":
        raise HTTPException(status_code=400, detail="The consolidated scope is read-only and cannot be approved.")
    repo = ReconciliationRepository(db)
    await repo.lock_claim_mutation(batch_id)
    try:
        count = await repo.batch_approve_suggestions(batch_id, request.min_confidence, account_id)
    except StaleDecisionError as error:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail="Records changed. Refresh the ledger."
        ) from error
    return ApiResponse.ok(BatchApproveResponse(approved_count=count, batch_id=batch_id))


@router.post(
    "/records/{record_id}/deny",
    response_model=ApiResponse[ReconciliationRecordItem],
    dependencies=[Depends(guard_record_unlocked)],
)
async def deny_suggested_match(
    record_id: str,
    action_req: ActionRequest = ActionRequest(),
    db: AsyncSession = Depends(get_db),
):
    """Single-click human dismissal of a SUGGESTED match -> moves to EXCEPTION."""
    repo = ReconciliationRepository(db)
    await repo.lock_claim_mutation()
    log = await _active_decision(repo, record_id)
    if log.match_status != "SUGGESTED":
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Only suggestions can be denied.")
    return await _append_decision(
        repo,
        log,
        match_status="EXCEPTION",
        human_action="DENIED",
        diagnostic_type="UNRESOLVED",
        diagnostic_note=f"Human CA rejected suggestion{': ' + action_req.note if action_req.note else ''}",
    )


@router.post(
    "/records/{record_id}/revert",
    response_model=ApiResponse[ReconciliationRecordItem],
    dependencies=[Depends(guard_record_unlocked)],
)
async def revert_human_action(
    record_id: str,
    action_req: ActionRequest = ActionRequest(),
    db: AsyncSession = Depends(get_db),
):
    """Reverts a human APPROVED or DENIED action back to SUGGESTED."""
    repo = ReconciliationRepository(db)
    await repo.lock_claim_mutation()
    log = await _active_decision(repo, record_id)
    if log.human_action not in ("APPROVED", "DENIED"):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Only approved or denied suggestions can be reverted.",
        )

    if (
        log.human_action == "DENIED"
        and log.rzp_settlement_id is not None
        and await repo.has_other_settlement_claim(log, log.rzp_settlement_id, include_suggestions=True)
    ):
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Another record claims the same settlement.")

    diagnostic_type = log.diagnostic_type
    if diagnostic_type == "UNRESOLVED" and log.rzp_settlement_id is not None:
        diagnostic_type = {"TIER_0": "DATE_AMOUNT_FALLBACK", "TIER_2": "FUZZY_MATCH"}.get(log.match_tier, "EXACT_MATCH")
    return await _append_decision(
        repo,
        log,
        match_status="SUGGESTED",
        human_action=None,
        diagnostic_type=diagnostic_type,
        diagnostic_note=f"{log.diagnostic_note} [Reverted by CA{': ' + action_req.note if action_req.note else ''}]",
    )


@router.post(
    "/records/{record_id}/resolve-conflict",
    response_model=ApiResponse[ReconciliationRecordItem],
    dependencies=[Depends(guard_record_unlocked)],
)
async def resolve_conflict(
    record_id: str,
    resolve_req: ConflictResolveRequest,
    db: AsyncSession = Depends(get_db),
):
    """Resolves a CONFLICT by binding to the chosen settlement ID or dismissing the match."""
    repo = ReconciliationRepository(db)
    setl_repo = SettlementRepository(db)

    await repo.lock_claim_mutation()
    log = await _active_decision(repo, record_id)
    if log.match_status != "CONFLICT":
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Only conflicts can be resolved.")

    chosen_setl_id = resolve_req.chosen_settlement_id.strip() if resolve_req.chosen_settlement_id else ""
    note = f": {resolve_req.note}" if resolve_req.note else ""
    bank_amt = to_decimal(log.bank_transaction.amount) if log.bank_transaction else to_decimal(0)

    if chosen_setl_id.upper() in {"NONE", "DISMISS", "UNLINK", "EXCEPTION"}:
        return await _append_decision(
            repo,
            log,
            match_status="EXCEPTION",
            human_action="DISMISSED",
            diagnostic_type="UNRESOLVED",
            rzp_settlement_id=None,
            confidence_score=None,
            delta_amount=bank_amt,
            diagnostic_note=f"Conflict dismissed by CA: unlinked from settlement.{note}",
        )

    target_setl = await setl_repo.get_by_settlement_id(chosen_setl_id)
    if not target_setl:
        target_setl = await setl_repo.get_by_id(chosen_setl_id)
    if target_setl is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Settlement not found")
    if await repo.has_other_settlement_claim(log, target_setl.id, include_suggestions=False):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail="Another record already matches this settlement."
        )

    bank_ref = (log.bank_transaction.utr or f"ID:{log.bank_tx_id[:8]}") if log.bank_transaction else log.id
    competing_logs = await repo.get_competing_conflict_logs(log.batch_id, target_setl.id, log.id)
    displaced: list[tuple[ReconciliationLog, dict[str, object]]] = [
        (
            comp,
            {
                "match_status": "EXCEPTION",
                "human_action": "AUTO_DISPLACED",
                "diagnostic_type": "UNRESOLVED",
                "rzp_settlement_id": None,
                "confidence_score": None,
                "delta_amount": to_decimal(comp.bank_transaction.amount) if comp.bank_transaction else to_decimal(0),
                "diagnostic_note": (
                    f"Settlement {target_setl.settlement_id} was manually allocated to bank row ({bank_ref}). "
                    "Transferred to EXCEPTION for separate audit."
                ),
            },
        )
        for comp in competing_logs
    ]
    return await _append_decision(
        repo,
        log,
        displaced=displaced,
        rzp_settlement_id=target_setl.id,
        match_status="MATCHED",
        human_action="RESOLVED",
        confidence_score=1.00,
        delta_amount=abs(bank_amt - to_decimal(target_setl.amount)),
        diagnostic_note=f"Conflict manually resolved to {target_setl.settlement_id}.{note}",
    )


EXPORT_PAGE_SIZE = 1000

CSV_LEDGER_HEADERS = (
    "Date",
    "Direction",
    "Bank Description",
    "Bank UTR",
    "Bank Amount (INR)",
    "Razorpay Settlement ID",
    "Razorpay Net (INR)",
    "Razorpay Gross (INR)",
    "Fees (INR)",
    "GST (INR)",
    "Match Status",
    "Match Tier",
    "Confidence %",
    "Diagnostic Type",
    "Diagnostic Note",
    "Human Action",
)


def _log_to_csv_row(log: ReconciliationLog) -> list[str]:
    bank = log.bank_transaction
    rzp = log.rzp_settlement
    return [
        bank.date.strftime("%Y-%m-%d") if bank else "",
        _csv_text(bank.direction) if bank else "CREDIT",
        _csv_text(bank.description) if bank else "",
        _csv_text(bank.utr) if bank else "",
        f"{to_decimal(bank.amount):.2f}" if bank else "0.00",
        _csv_text(rzp.settlement_id) if rzp else "",
        f"{to_decimal(rzp.amount):.2f}" if rzp else "",
        f"{to_decimal(rzp.gross_amount):.2f}" if rzp else "",
        f"{to_decimal(rzp.fees):.2f}" if rzp else "",
        f"{to_decimal(rzp.tax):.2f}" if rzp else "",
        _csv_text(log.match_status),
        _csv_text(log.match_tier),
        (
            f"{log.confidence_score * 100:.1f}%"
            if log.confidence_score is not None
            else ("100.0%" if log.match_status == "MATCHED" else "N/A")
        ),
        _csv_text(log.diagnostic_type),
        _csv_text(log.diagnostic_note),
        _csv_text(log.human_action) or "AUTO",
    ]


def _csv_rows_to_bytes(rows: Iterable[Sequence[str]]) -> bytes:
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerows(rows)
    return output.getvalue().encode("utf-8")


async def _next_repo_page(
    repo: ReconciliationRepository,
    batch_id: str,
    page_size: int,
    cursor: tuple[datetime, str] | None,
    account_id: str | None = None,
) -> tuple[Sequence[ReconciliationLog], tuple[datetime, str] | None]:
    """Fetches one page using keyset cursor pagination when available, with legacy stub fallback."""
    if hasattr(repo, "get_active_logs_cursor"):
        kwargs = {"batch_id": batch_id, "page_size": page_size, "cursor": cursor}
        if account_id:
            kwargs["account_id"] = account_id
        return await repo.get_active_logs_cursor(**kwargs)

    # Compatibility fallback for minimal unit-test repo stubs that only define get_active_logs.
    page_num = 1 if cursor is None else int(cursor[1])
    kwargs = {"batch_id": batch_id, "page": page_num, "page_size": page_size}
    if account_id:
        kwargs["account_id"] = account_id
    chunk, total = await repo.get_active_logs(**kwargs)
    has_more = bool(chunk) and (page_num * page_size < total)
    next_cursor = (datetime.min, str(page_num + 1)) if has_more else None
    return chunk, next_cursor


async def _iter_active_log_pages(
    repo: ReconciliationRepository,
    batch_id: str,
    page_size: int | None = None,
    account_id: str | None = None,
) -> AsyncIterator[Sequence[ReconciliationLog]]:
    """Yields active log pages sequentially so large batches export without OFFSET drift."""
    effective_page_size = page_size if page_size is not None else EXPORT_PAGE_SIZE
    cursor: tuple[datetime, str] | None = None
    while True:
        chunk, cursor = await _next_repo_page(repo, batch_id, effective_page_size, cursor, account_id)
        if not chunk:
            break
        yield chunk
        if cursor is None:
            break


async def _all_active_logs(
    repo: ReconciliationRepository,
    batch_id: str,
    page_size: int | None = None,
    account_id: str | None = None,
) -> list[ReconciliationLog]:
    """Every active log in the batch, fetched page by page so large batches are not truncated."""
    logs: list[ReconciliationLog] = []
    async for chunk in _iter_active_log_pages(repo, batch_id, page_size=page_size, account_id=account_id):
        logs.extend(chunk)
    return logs


@asynccontextmanager
async def _export_session_scope(request: Request) -> AsyncIterator[AsyncSession]:
    """Opens a short-lived DB session per export page so streaming never outlives Depends(get_db)."""
    db_override = request.app.dependency_overrides.get(get_db)
    if db_override is None:
        async with async_session_factory() as session:
            yield session
        return

    provided = db_override()
    if inspect.isasyncgen(provided):
        async_gen = cast(AsyncGenerator[AsyncSession, None], provided)
        session = await anext(async_gen)
        try:
            yield session
        except GeneratorExit:
            raise
        except BaseException as exc:
            await async_gen.athrow(exc)
        else:
            try:
                await anext(async_gen)
            except StopAsyncIteration:
                pass
        finally:
            await async_gen.aclose()
        return

    if hasattr(provided, "__aenter__"):
        async with provided as session:
            yield session
        return

    if inspect.isawaitable(provided):
        yield await provided
        return

    yield provided


async def _fetch_csv_export_page(
    request: Request,
    batch_id: str,
    cursor: tuple[datetime, str] | None,
    account_id: str | None = None,
) -> tuple[bytes, tuple[datetime, str] | None]:
    """Fetches and serializes one CSV export page inside its own DB session scope."""
    async with _export_session_scope(request) as page_db:
        repo = ReconciliationRepository(page_db)
        chunk, next_cursor = await _next_repo_page(repo, batch_id, EXPORT_PAGE_SIZE, cursor, account_id)
        payload = _csv_rows_to_bytes(_log_to_csv_row(log) for log in chunk) if chunk else b""
        return payload, next_cursor


def _safe_filename_part(value: str) -> str:
    """Restricts batch IDs in Content-Disposition filenames to conservative path-safe characters."""
    cleaned = re.sub(r"[^A-Za-z0-9_.-]", "_", value)
    cleaned = re.sub(r"\.{2,}", "_", cleaned).strip(".")
    return cleaned or "default"


@router.get("/{batch_id}/export")
async def export_reconciliation_csv(
    request: Request,
    batch_id: str = "default",
    account_id: str | None = Query(default=None, max_length=36),
):
    """Streams a complete reconciliation audit ledger CSV across keyset-paginated pages."""
    first_payload, cursor = await _fetch_csv_export_page(request, batch_id, None, account_id)
    safe_batch_id = _safe_filename_part(batch_id)

    async def _stream_csv() -> AsyncIterator[bytes]:
        yield _csv_rows_to_bytes((CSV_LEDGER_HEADERS,))
        if first_payload:
            yield first_payload
        next_cursor = cursor
        while next_cursor is not None:
            page_payload, next_cursor = await _fetch_csv_export_page(request, batch_id, next_cursor, account_id)
            if page_payload:
                yield page_payload

    return StreamingResponse(
        _stream_csv(),
        media_type="text/csv",
        headers={"Content-Disposition": f"attachment; filename=recongrid_audit_{safe_batch_id}.csv"},
    )


@router.get("/{batch_id}/export-xlsx")
async def export_reconciliation_xlsx(
    batch_id: str = "default",
    account_id: str | None = Query(default=None, max_length=36),
    db: AsyncSession = Depends(get_db),
):
    """Downloads a styled Excel workbook: summary, reconciled ledger and exceptions."""
    repo = ReconciliationRepository(db)
    logs = await _all_active_logs(repo, batch_id, account_id=account_id)
    content = build_reconciliation_workbook(batch_id, logs)
    return Response(
        content=content,
        media_type=XLSX_MEDIA_TYPE,
        headers={"Content-Disposition": f"attachment; filename=recongrid_audit_{batch_id}.xlsx"},
    )


@router.get("/{batch_id}/export-tally-xml")
async def export_tally_xml(
    batch_id: str = "default",
    account_id: str | None = Query(default=None, max_length=36),
    bank_ledger: str = Query(default=BANK_LEDGER, min_length=1, max_length=255),
    charges_ledger: str = Query(default=GATEWAY_CHARGES_LEDGER, min_length=1, max_length=255),
    gst_ledger: str = Query(default=INPUT_GST_LEDGER, min_length=1, max_length=255),
    clearing_ledger: str = Query(default=CLEARING_LEDGER, min_length=1, max_length=255),
    db: AsyncSession = Depends(get_db),
):
    """Downloads matched settlements as balanced Tally Prime Journal vouchers."""
    repo = ReconciliationRepository(db)
    logs = await _all_active_logs(repo, batch_id, account_id=account_id)
    try:
        export = build_tally_xml(
            logs,
            bank_ledger=bank_ledger,
            charges_ledger=charges_ledger,
            gst_ledger=gst_ledger,
            clearing_ledger=clearing_ledger,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from exc
    return Response(
        content=export.xml,
        media_type="application/xml",
        headers={
            "Content-Disposition": "attachment; filename=reconciliation_tally_vouchers.xml",
            "X-Skipped-Vouchers": str(len(export.skipped)),
        },
    )


async def _logs_and_refund_totals(db: AsyncSession, batch_id: str, account_id: str | None = None) -> tuple[list, dict[str, Decimal]]:
    """Every active log of the batch and the processed refunds of the settlements they reference."""
    repo = ReconciliationRepository(db)
    logs = await _all_active_logs(repo, batch_id, account_id=account_id)
    settlement_ids = {log.rzp_settlement.settlement_id for log in logs if log.rzp_settlement is not None}
    locked = await repo.get_locked_batch(batch_id)
    if locked is not None:
        # A refund that arrives after sign-off must not change the signed-off figures.
        return logs, {key: Decimal(value) for key, value in (locked.refund_snapshot or {}).items()}
    return logs, await SettlementRepository(db).get_processed_refund_totals(settlement_ids)


async def _batch_tax_schedule(db: AsyncSession, batch_id: str, intra_state: bool, account_id: str | None = None) -> TaxSchedule:
    logs, refund_totals = await _logs_and_refund_totals(db, batch_id, account_id)
    return DiagnosticsService.calculate_batch_tax_schedule(
        batch_id,
        logs,
        intra_state=intra_state,
        refund_totals=refund_totals,
    )


@router.get("/{batch_id}/waterfall", response_model=ApiResponse[FeeWaterfallResponse])
async def get_fee_waterfall(
    batch_id: str = "default",
    account_id: str | None = Query(default=None, max_length=36),
    db: AsyncSession = Depends(get_db),
):
    """Fee and tax waterfall over every active record of the batch, independent of ledger filters and paging."""
    logs, refund_totals = await _logs_and_refund_totals(db, batch_id, account_id)
    waterfall = build_fee_waterfall(batch_id, logs, refund_totals=refund_totals)
    return ApiResponse.ok(FeeWaterfallResponse.model_validate(waterfall))


@router.get("/{batch_id}/tax-schedule")
async def get_tax_schedule(
    batch_id: str = "default",
    account_id: str | None = Query(default=None, max_length=36),
    intra_state: bool = Query(True, description="Split GST into CGST+SGST (true) or report it as IGST (false)"),
    db: AsyncSession = Depends(get_db),
):
    """Section 194-O TDS and GST input tax credit totals for the batch, with TDS deviations."""
    schedule = await _batch_tax_schedule(db, batch_id, intra_state, account_id)
    return ApiResponse.ok(asdict(schedule))


@router.get("/{batch_id}/tax-schedule/export")
async def export_tax_schedule(
    batch_id: str = "default",
    account_id: str | None = Query(default=None, max_length=36),
    intra_state: bool = Query(True, description="Split GST into CGST+SGST (true) or report it as IGST (false)"),
    db: AsyncSession = Depends(get_db),
):
    """CSV of the tax schedule with a CA signature and UDIN attestation block."""
    schedule = await _batch_tax_schedule(db, batch_id, intra_state, account_id)
    output = io.StringIO()
    csv.writer(output).writerows(tax_schedule_csv_rows(schedule, _csv_text))
    return Response(
        content=output.getvalue(),
        media_type="text/csv",
        headers={"Content-Disposition": f"attachment; filename=recongrid_tax_schedule_{batch_id}.csv"},
    )


@router.get("/{batch_id}/scorecard/export")
async def export_scorecard_report(
    batch_id: str = "default",
    account_id: str | None = Query(default=None, max_length=36),
    db: AsyncSession = Depends(get_db),
):
    """Generates and downloads a formal Chartered Accountant reconciliation scorecard report."""
    repo = ReconciliationRepository(db)
    scorecard = await repo.get_scorecard_metrics(batch_id=batch_id, account_id=account_id)

    lines = [
        "=" * 90,
        f"RECONGRID AI - FORMAL RECONCILIATION AUDIT SCORECARD (BATCH: {batch_id.upper()})",
        "=" * 90,
        f"Generated At: {scorecard.get('batch_id', batch_id)}",
        f"Throughput:   {scorecard['rows_per_second']} rows/sec (Wall time: {scorecard['processing_time_seconds']}s)",
        f"Conservation: {'100% CONSERVED (0 lost)' if scorecard['is_fully_accounted'] else 'UNBALANCED'}",
        "-" * 90,
        "1. SUMMARY TOTALS & RECONCILIATION RATE",
        f"   Total Bank Ingested Rows:     {scorecard['total_rows_processed']:>8d}  |  Amount: INR {scorecard['total_ingested_amount']:>14,.2f}",
        f"   Total Reconciled Amount:      {scorecard['total_matched_count']:>8d}  |  Amount: INR {scorecard['total_reconciled_amount']:>14,.2f}",
        f"   Total Exception Amount:       {scorecard['total_exception_count']:>8d}  |  Amount: INR {scorecard['total_exception_amount']:>14,.2f}",
        f"   Total Pending Amount:         {scorecard['total_pending_count']:>8d}  |  Amount: INR {scorecard['total_pending_amount']:>14,.2f}",
        f"   Overall Net Match Rate:       {scorecard['total_matched_percentage']:>8.2f}%",
        "-" * 90,
        "2. TIERED RESOLUTION BREAKDOWN",
        f"   - Tier 1 (Exact & Normalized UTR): {scorecard['tier_1_count']:>6d} rows ({scorecard['tier_1_percentage']}%)",
        f"   - Tier 2 (Fuzzy Descriptor >=90%): {scorecard['tier_2_count']:>6d} rows ({scorecard['tier_2_percentage']}%)",
        f"   - Tier 0 (Date Window Fallback):   {scorecard['tier_0_count']:>6d} rows ({scorecard['tier_0_percentage']}%)",
        f"   - Tier 3 (Diagnostic & Subset-Sum):{scorecard['tier_3_count']:>6d} rows ({scorecard['tier_3_percentage']}%)",
        "-" * 90,
        "3. UNRESOLVED ANOMALIES & AUDIT VARIANCE",
        f"   Total Residual Exceptions: {len(scorecard['exceptions'])}",
        "",
        f"{'Row #':<6} | {'Bank Tx ID':<12} | {'Amount (INR)':<14} | {'Reason Code':<22} | {'Diagnostic Note'}",
        "-" * 90,
    ]

    for idx, exc in enumerate(scorecard["exceptions"], 1):
        lines.append(
            f"{idx:<6d} | {str(exc['bank_transaction_id'])[:12]:<12} | "
            f"INR {exc['amount']:>10,.2f} | {exc['reason_code']:<22} | {exc['diagnostic_note']}"
        )

    lines.extend(
        [
            "=" * 90,
            "END OF AUDIT SCORECARD REPORT - RECONGRID AI ENGINE",
            "=" * 90,
        ]
    )

    report_text = "\n".join(lines)
    return Response(
        content=report_text,
        media_type="text/plain",
        headers={"Content-Disposition": f"attachment; filename=recongrid_scorecard_{batch_id}.txt"},
    )
