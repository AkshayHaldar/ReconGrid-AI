"""Razorpay Webhook receiver API Route."""

import hashlib
import json
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import APIRouter, BackgroundTasks, Depends, Header, HTTPException, Query, Request, status
from sqlalchemy import delete, func, select, update
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.database import async_session_factory, get_db
from app.core.locks import lock_batch, lock_ledger_freeze
from app.core.logging import logger
from app.core.security import razorpay_webhook_guard
from app.models.razorpay_settlement import RazorpayRefund
from app.models.webhook_event import ProcessedWebhookEvent
from app.repositories.adjustment_repo import AdjustmentRepository
from app.repositories.bank_repo import BankRepository
from app.repositories.reconciliation_repo import ReconciliationRepository
from app.repositories.settlement_repo import SettlementRepository
from app.schemas.adjustment import RazorpayDisputePayload
from app.schemas.common import ApiResponse
from app.schemas.razorpay import RazorpayRefundPayload
from app.schemas.webhook import WebhookAckResponse, WebhookEventItem, WebhookHealth
from app.services.batch_lock import BatchLockedError
from app.services.reconciliation import ReconciliationEngine
from app.utils.money import paise_to_rupees

router = APIRouter(prefix="/webhooks", tags=["Webhooks"])

DISPUTE_PREFIX = "payment.dispute."
SETTLEMENT_EVENTS = ("settlement.processed", "settlement.failed")

# Deliveries refused before they were accepted are stored with these statuses so the UI can show them.
REJECTED_SIGNATURE = "REJECTED_SIGNATURE"
REJECTED_MALFORMED = "REJECTED_MALFORMED"
REJECTED_STATUSES = (REJECTED_SIGNATURE, REJECTED_MALFORMED)
MAX_REJECTED_ROWS = 50  # unauthenticated callers can create these, so only the newest are kept
MAX_STORED_BODY_CHARS = 4096
IDLE_AFTER = timedelta(hours=24)
RECENT_EVENTS_DEFAULT = 15
WEBHOOK_BATCH_ID = "default"  # settlement webhooks are reconciled against the default bank batch


def _as_utc(value: datetime) -> datetime:
    """SQLite hands back naive datetimes; everything stored here is UTC."""
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


async def record_rejected_delivery(raw_body: bytes, reason: str) -> None:
    """Remember a refused delivery with its own session; never let bookkeeping change the 400."""
    try:
        # Refused bodies are attacker controlled: cap what is decoded and parsed before anything else.
        # A UTF-8 character is at most 4 bytes, so this window always holds the stored characters.
        window = raw_body[: MAX_STORED_BODY_CHARS * 4]
        text_body = window.decode("utf-8", errors="replace")
        truncated = len(raw_body) > len(window) or len(text_body) > MAX_STORED_BODY_CHARS
        event_type = "unknown"
        if len(raw_body) <= len(window):  # an oversized body is never parsed, so no event type for it
            try:
                parsed = json.loads(text_body)
                if isinstance(parsed, dict) and isinstance(parsed.get("event"), str):
                    event_type = parsed["event"][:64]
            except ValueError:
                pass
        row_id = "rej_" + hashlib.sha256(raw_body).hexdigest()[:60]
        now = datetime.now(UTC)
        async with async_session_factory() as db:
            existing = await db.scalar(
                select(ProcessedWebhookEvent).where(ProcessedWebhookEvent.razorpay_event_id == row_id)
            )
            if existing is not None:
                # The gateway retrying the same bad delivery only moves the timestamp.
                existing.received_at = now
                existing.processing_status = reason
            else:
                db.add(
                    ProcessedWebhookEvent(
                        razorpay_event_id=row_id,
                        event_type=event_type,
                        processing_status=reason,
                        payload={
                            "raw_body": text_body[:MAX_STORED_BODY_CHARS],
                            "truncated": truncated,
                        },
                        received_at=now,
                    )
                )
            await db.flush()
            keep = (
                select(ProcessedWebhookEvent.id)
                .where(ProcessedWebhookEvent.processing_status.in_(REJECTED_STATUSES))
                .order_by(ProcessedWebhookEvent.received_at.desc())
                .limit(MAX_REJECTED_ROWS)
            )
            await db.execute(
                delete(ProcessedWebhookEvent).where(
                    ProcessedWebhookEvent.processing_status.in_(REJECTED_STATUSES),
                    ProcessedWebhookEvent.id.not_in(keep),
                )
            )
            await db.commit()
    except Exception:
        logger.exception("webhook_rejection_record_failed", reason=reason)


_HTTP_413_STATUS: int = getattr(status, "HTTP_413_CONTENT_TOO_LARGE", 413)


async def recording_webhook_guard(
    request: Request,
    x_razorpay_signature: str = Header(default="", alias="X-Razorpay-Signature"),
) -> bytes:
    """razorpay_webhook_guard, plus a record of the delivery when the signature is refused."""
    try:
        return await razorpay_webhook_guard(request, x_razorpay_signature)
    except HTTPException as exc:
        if exc.status_code == _HTTP_413_STATUS:
            raise
        raw_body = getattr(request.state, "webhook_raw_body", b"")
        await record_rejected_delivery(raw_body, REJECTED_SIGNATURE)
        raise


async def _lock_batches(db: AsyncSession, batch_ids: Sequence[str]) -> None:
    """Take the extra batch locks of a refund event. The caller already holds WEBHOOK_BATCH_ID.

    Only webhook reconciliation holds more than one batch lock, always the default one first and the
    rest in sorted order, so two writers can never wait on each other in a cycle.
    """
    for batch_id in sorted(set(batch_ids) - {WEBHOOK_BATCH_ID}):
        await lock_batch(db, batch_id)


async def reconcile_webhook_event(event_id: str) -> bool:
    """Claim a QUEUED event and reconcile it in one transaction. True when this call processed it.

    The in-process fast path and the outbox worker (python -m app.worker) both come through here. The
    batch lock plus the QUEUED re-check (FOR UPDATE SKIP LOCKED on PostgreSQL) mean only one caller
    processes an event. There is no separate in-progress status: a crash rolls the attempt back and
    the row stays QUEUED until the worker picks it up again.
    """
    async with async_session_factory() as db:
        try:
            # Serialize snapshots of the batch across API and worker processes, not just coroutines.
            # The freeze lock always comes first: sign-off takes it before any batch lock, so taking it
            # later (inside the settlement upsert) could deadlock against a sign-off.
            await lock_ledger_freeze(db)
            await lock_batch(db, WEBHOOK_BATCH_ID)
            event = await db.scalar(
                select(ProcessedWebhookEvent)
                .where(
                    ProcessedWebhookEvent.razorpay_event_id == event_id,
                    ProcessedWebhookEvent.processing_status == "QUEUED",
                )
                .with_for_update(skip_locked=True)
            )
        except OperationalError as exc:
            # e.g. SQLite gave up waiting for the write lock. Nothing was written; the event stays QUEUED.
            logger.warning("webhook_reconciliation_busy", event_id=event_id, error=str(exc))
            return False
        if event is None:
            return False  # already processed or failed, or another transaction holds it
        try:
            settlement_repo = SettlementRepository(db)
            batch_ids: Sequence[str] = [WEBHOOK_BATCH_ID]
            # Set for events that change a payout already on the ledger: only its rows are decided again.
            recheck: frozenset[str] = frozenset()
            if event.event_type.startswith(DISPUTE_PREFIX):
                entity = event.payload["payload"]["dispute"]["entity"]
                record = RazorpayDisputePayload.model_validate(entity).to_record(entity)
                adjustments = AdjustmentRepository(db)
                record["settlement_id"] = record["settlement_id"] or await adjustments.settlement_for_payment(
                    record["entity_id"]
                )
                # Lock before writing: a sync of one of these batches may be about to update the same rows.
                stored = await adjustments.get(record["adjustment_id"])
                linked = (stored.settlement_id if stored else None) or record["settlement_id"]
                if linked:
                    await _lock_batches(db, await settlement_repo.get_active_batches_for_settlement(linked))
                dispute = await adjustments.upsert(record)
                if not dispute.settlement_id:
                    # The next settlement report links it to a payout.
                    event.processing_status = "PROCESSED"
                    await db.commit()
                    return True
                recheck = frozenset({dispute.settlement_id})
                batch_ids = await settlement_repo.get_active_batches_for_settlement(dispute.settlement_id) or batch_ids
                await _lock_batches(db, batch_ids)
            elif event.event_type == "refund.processed":
                entity = event.payload["payload"]["refund"]["entity"]
                record = RazorpayRefundPayload.model_validate(entity).to_record(entity)
                # Lock before writing: a sync of one of these batches may be about to update the same rows.
                linked = await db.scalar(
                    select(RazorpayRefund.settlement_id).where(RazorpayRefund.refund_id == record["refund_id"])
                )
                if linked:
                    await _lock_batches(db, await settlement_repo.get_active_batches_for_settlement(linked))
                refund = await settlement_repo.upsert_refund(record)
                if not refund.settlement_id:
                    event.processing_status = "PROCESSED"
                    await db.commit()
                    return True
                batch_ids = await settlement_repo.get_active_batches_for_settlement(refund.settlement_id) or batch_ids
                await _lock_batches(db, batch_ids)
            else:
                setl_data = event.payload["payload"]["settlement"]["entity"]
                amount_inr = paise_to_rupees(setl_data.get("amount", 0))
                fees_inr = paise_to_rupees(setl_data.get("fees", 0))
                tax_inr = paise_to_rupees(setl_data.get("tax", 0))
                created_ts = setl_data.get("created_at")
                dt = datetime.fromtimestamp(created_ts, UTC) if created_ts else datetime.now(UTC)
                settlement_id = setl_data.get("id") or f"setl_{hashlib.sha256(event_id.encode()).hexdigest()[:59]}"
                if event.event_type == "settlement.failed":
                    recheck = frozenset({settlement_id})
                    batch_ids = await settlement_repo.get_active_batches_for_settlement(settlement_id) or batch_ids
                    await _lock_batches(db, batch_ids)
                await settlement_repo.upsert_settlement(
                    {
                        "settlement_id": settlement_id,
                        "amount": amount_inr,
                        "gross_amount": amount_inr + fees_inr + tax_inr,
                        "fees": fees_inr,
                        "tax": tax_inr,
                        "utr": setl_data.get("utr"),
                        "status": (
                            "failed"
                            if event.event_type == "settlement.failed"
                            else setl_data.get("status", "processed")
                        ),
                        "settlement_created_at": dt,
                        "raw_payload": setl_data,
                        "is_test_mode": True,
                    }
                )

            # Trigger immediate reconciliation
            bank_repo = BankRepository(db)
            recon_repo = ReconciliationRepository(db)
            engine = ReconciliationEngine(recon_repo)

            all_setls = await settlement_repo.get_all()
            for batch_id in batch_ids:
                bank_txs = await bank_repo.get_all_by_batch(batch_id)
                if not bank_txs:
                    continue
                try:
                    if recheck:
                        await engine.reconcile_batch(
                            bank_txs, all_setls, batch_id=batch_id, incremental=True, recheck_settlement_ids=recheck
                        )
                    else:
                        await engine.reconcile_batch(bank_txs, all_setls, batch_id=batch_id)
                except BatchLockedError:
                    # The settlement or refund is stored, but a signed-off period is never re-matched.
                    logger.warning("webhook_reconciliation_skipped_batch_locked", event_id=event_id, batch_id=batch_id)
            event.processing_status = "PROCESSED"
            await db.commit()
            return True
        except Exception:
            await db.rollback()
            logger.exception("webhook_reconciliation_failed", event_id=event_id)
            # Roll back partial settlement/reconciliation writes before marking failure, and never
            # overwrite an outcome another worker committed in the meantime.
            await db.execute(
                update(ProcessedWebhookEvent)
                .where(
                    ProcessedWebhookEvent.razorpay_event_id == event_id,
                    ProcessedWebhookEvent.processing_status == "QUEUED",
                )
                .values(processing_status="FAILED")
            )
            await db.commit()
            return False


@router.post("/razorpay", response_model=ApiResponse[WebhookAckResponse])
async def handle_razorpay_webhook(
    request: Request,
    background_tasks: BackgroundTasks,
    raw_body: bytes = Depends(recording_webhook_guard),
    db: AsyncSession = Depends(get_db),
):
    """Verify and commit the event before acknowledging; reconcile after response."""
    inr_refund = inr_dispute = False
    try:
        payload = json.loads(raw_body.decode("utf-8"))
        if not isinstance(payload, dict):
            raise ValueError("Webhook body must be an object")
        settlement = payload.get("payload", {}).get("settlement", {}).get("entity", {})
        if not isinstance(settlement, dict):
            raise ValueError("Settlement entity must be an object")
        if payload.get("event") in SETTLEMENT_EVENTS and not settlement:
            raise ValueError("Settlement events require an entity")
        if payload.get("event") == "refund.processed":
            refund_entity = payload.get("payload", {}).get("refund", {}).get("entity")
            refund = RazorpayRefundPayload.model_validate(refund_entity)
            if refund.status != "processed":
                raise ValueError("Processed refund events require a processed refund")
            inr_refund = refund.currency == "INR"
        if str(payload.get("event", "")).startswith(DISPUTE_PREFIX):
            dispute_entity = payload.get("payload", {}).get("dispute", {}).get("entity")
            inr_dispute = RazorpayDisputePayload.model_validate(dispute_entity).currency == "INR"
        settlement_id = settlement.get("id")
        if settlement_id is not None and (not isinstance(settlement_id, str) or len(settlement_id) > 64):
            raise ValueError("Invalid settlement ID")
    except (ValueError, UnicodeError, AttributeError):
        await record_rejected_delivery(raw_body, REJECTED_MALFORMED)
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Malformed JSON webhook body")

    # Stable across processes and restarts, unlike Python's randomized hash().
    event_id = payload.get("id") or payload.get("event_id") or hashlib.sha256(raw_body).hexdigest()
    event_type = payload.get("event", "unknown")
    if not isinstance(event_id, str) or len(event_id) > 64 or not isinstance(event_type, str) or len(event_type) > 64:
        await record_rejected_delivery(raw_body, REJECTED_MALFORMED)
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid webhook event metadata")
    created_at = payload.get("created_at")
    if created_at is not None:
        if isinstance(created_at, bool) or not isinstance(created_at, (int, float)):
            await record_rejected_delivery(raw_body, REJECTED_MALFORMED)
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid webhook timestamp")
        if settings.WEBHOOK_REPLAY_WINDOW_SECONDS > 0:
            age_seconds = abs(datetime.now(UTC).timestamp() - created_at)
            if age_seconds > settings.WEBHOOK_REPLAY_WINDOW_SECONDS:
                logger.warning(
                    "webhook_replay_rejected",
                    event_id=event_id,
                    created_at=created_at,
                    age_seconds=round(age_seconds, 2),
                    window_seconds=settings.WEBHOOK_REPLAY_WINDOW_SECONDS,
                )
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Webhook timestamp is outside the allowed replay window",
                )
    stmt = select(ProcessedWebhookEvent).where(ProcessedWebhookEvent.razorpay_event_id == event_id)
    existing = (await db.execute(stmt)).scalar_one_or_none()
    if existing is not None and existing.processing_status == "FAILED":
        # Only one concurrent retry may claim a failed event.
        claimed = await db.scalar(
            update(ProcessedWebhookEvent)
            .where(ProcessedWebhookEvent.id == existing.id, ProcessedWebhookEvent.processing_status == "FAILED")
            .values(processing_status="QUEUED")
            .returning(ProcessedWebhookEvent.id)
        )
        await db.commit()
        if claimed is not None:
            if settings.WEBHOOK_INLINE_RECONCILE:
                background_tasks.add_task(reconcile_webhook_event, event_id)
            return ApiResponse.ok(
                WebhookAckResponse(status="queued", event_id=event_id, action_taken="RECONCILIATION_QUEUED")
            )
    if existing is not None:
        logger.info("duplicate_webhook_ignored", event_id=event_id, event_type=event_type)
        return ApiResponse.ok(WebhookAckResponse(status="ok", event_id=event_id, action_taken="DUPLICATE_IGNORED"))

    should_queue = event_type in SETTLEMENT_EVENTS or inr_refund or inr_dispute
    db.add(
        ProcessedWebhookEvent(
            razorpay_event_id=event_id,
            event_type=event_type,
            processing_status="QUEUED" if should_queue else "PROCESSED",
            payload=payload,
            received_at=datetime.now(UTC),
        )
    )
    try:
        # The worker must see the event even if dependency teardown has not run.
        await db.commit()
    except IntegrityError:
        await db.rollback()
        if await db.scalar(stmt) is None:
            raise
        return ApiResponse.ok(WebhookAckResponse(status="ok", event_id=event_id, action_taken="DUPLICATE_IGNORED"))

    # The QUEUED row is the outbox entry; the worker recovers it if this in-process task never finishes.
    if should_queue and settings.WEBHOOK_INLINE_RECONCILE:
        background_tasks.add_task(reconcile_webhook_event, event_id)
    return ApiResponse.ok(
        WebhookAckResponse(
            status="queued" if should_queue else "ok",
            event_id=event_id,
            action_taken="RECONCILIATION_QUEUED" if should_queue else "EVENT_RECORDED",
        )
    )


def _settlement_entity(payload: Any) -> dict[str, Any]:
    """Settlement entity of a stored payload, or {} when the payload is not shaped like one."""
    try:
        entity = payload["payload"]["settlement"]["entity"]
    except (KeyError, TypeError):
        return {}
    return entity if isinstance(entity, dict) else {}


def _is_inr_dispute(event: ProcessedWebhookEvent) -> bool:
    if not event.event_type.startswith(DISPUTE_PREFIX):
        return False
    try:
        return event.payload["payload"]["dispute"]["entity"]["currency"] == "INR"
    except (KeyError, TypeError):
        return False


def _event_item(event: ProcessedWebhookEvent) -> WebhookEventItem:
    entity = _settlement_entity(event.payload)
    settlement_id, utr = entity.get("id"), entity.get("utr")
    if event.processing_status == REJECTED_SIGNATURE:
        signature, ingestion = "INVALID", "REJECTED"
    elif event.processing_status == REJECTED_MALFORMED:
        # The signature matched, the body did not make sense.
        signature, ingestion = "MALFORMED", "REJECTED"
    elif event.processing_status == "FAILED":
        signature, ingestion = "VALID", "FAILED"
    elif (event.event_type in SETTLEMENT_EVENTS and entity) or _is_inr_dispute(event):
        signature, ingestion = "VALID", "RECONCILIATION_TRIGGERED"
    else:
        signature, ingestion = "VALID", "IGNORED"
    return WebhookEventItem(
        event_id=event.razorpay_event_id,
        event_type=event.event_type,
        received_at=_as_utc(event.received_at),
        settlement_id=settlement_id if isinstance(settlement_id, str) else None,
        utr=utr if isinstance(utr, str) else None,
        signature_status=signature,  # type: ignore[arg-type]
        ingestion_status=ingestion,  # type: ignore[arg-type]
        processing_status=event.processing_status,
        payload=event.payload if isinstance(event.payload, dict) else {},
    )


@router.get("/recent", response_model=ApiResponse[list[WebhookEventItem]])
async def list_recent_webhook_events(
    limit: int = Query(default=RECENT_EVENTS_DEFAULT, ge=1, le=50),
    db: AsyncSession = Depends(get_db),
):
    """Newest webhook deliveries first, including the ones refused for a bad signature or body."""
    stmt = (
        select(ProcessedWebhookEvent)
        .order_by(ProcessedWebhookEvent.received_at.desc(), ProcessedWebhookEvent.created_at.desc())
        .limit(limit)
    )
    events = (await db.execute(stmt)).scalars().all()
    return ApiResponse.ok([_event_item(event) for event in events])


@router.get("/health", response_model=ApiResponse[WebhookHealth])
async def webhook_health(db: AsyncSession = Depends(get_db)):
    """Heartbeat for the header: live, idle, or warning when an authenticated delivery was malformed."""
    rejected = ProcessedWebhookEvent.processing_status.in_(REJECTED_STATUSES)
    last_verified = await db.scalar(select(func.max(ProcessedWebhookEvent.received_at)).where(~rejected))
    last_rejected = await db.scalar(select(func.max(ProcessedWebhookEvent.received_at)).where(rejected))
    last_malformed = await db.scalar(
        select(func.max(ProcessedWebhookEvent.received_at)).where(
            ProcessedWebhookEvent.processing_status == REJECTED_MALFORMED
        )
    )
    last_verified = _as_utc(last_verified) if last_verified else None
    last_rejected = _as_utc(last_rejected) if last_rejected else None
    last_malformed = _as_utc(last_malformed) if last_malformed else None
    now = datetime.now(UTC)

    reason = None
    if last_rejected is not None:
        reason_status = await db.scalar(
            select(ProcessedWebhookEvent.processing_status)
            .where(rejected)
            .order_by(ProcessedWebhookEvent.received_at.desc())
            .limit(1)
        )
        reason = "INVALID_SIGNATURE" if reason_status == REJECTED_SIGNATURE else "MALFORMED_PAYLOAD"

    malformed_is_current = (
        last_malformed is not None
        and now - last_malformed <= IDLE_AFTER
        and (last_verified is None or last_malformed > last_verified)
    )
    invalid_sig_is_current = (
        last_rejected is not None
        and reason == "INVALID_SIGNATURE"
        and now - last_rejected <= IDLE_AFTER
        and (last_verified is None or last_rejected > last_verified)
    )
    if malformed_is_current:
        pulse = "warning"
        message = "A webhook was rejected because its payload was malformed."
    elif last_verified is not None and now - last_verified <= IDLE_AFTER:
        pulse = "live"
        message = (
            "Verified webhook received in the last 24 hours. Recent invalid-signature requests were ignored."
            if invalid_sig_is_current
            else "Verified webhook received in the last 24 hours."
        )
    else:
        pulse = "idle"
        message = (
            "No webhook received in the last 24 hours. Recent invalid-signature requests were ignored."
            if invalid_sig_is_current
            else "No webhook received in the last 24 hours."
        )
    return ApiResponse.ok(
        WebhookHealth(
            status=pulse,  # type: ignore[arg-type]
            last_verified_at=last_verified,
            last_rejected_at=last_rejected,
            last_rejection_reason=reason,  # type: ignore[arg-type]
            message=message,
        )
    )
