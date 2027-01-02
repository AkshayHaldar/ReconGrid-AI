"""Razorpay REST Client with cursor pagination, tenacity backoff, and idempotency."""

import hashlib
import json
from collections.abc import Sequence
from datetime import UTC, date, datetime
from typing import Any, cast
from zoneinfo import ZoneInfo

import httpx
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession
from tenacity import (
    AsyncRetrying,
    retry,
    retry_if_exception,
    stop_after_attempt,
    wait_exponential,
    wait_exponential_jitter,
)

from app.core.config import settings
from app.core.locks import lock_batch, lock_ledger_freeze
from app.core.logging import logger
from app.core.security import resolve_secret, verify_razorpay_signature
from app.models.razorpay_settlement import RazorpaySettlement
from app.repositories.adjustment_repo import AdjustmentRepository
from app.repositories.bank_repo import BankRepository
from app.repositories.reconciliation_repo import ReconciliationRepository
from app.repositories.settlement_repo import SettlementRepository
from app.schemas.adjustment import RazorpayReportAdjustment
from app.schemas.razorpay import RazorpayRefundPayload, RazorpaySyncResponse
from app.services.batch_lock import BatchLockedError
from app.services.gateway_adapter import GatewayAdapter, NormalizedSettlement, WebhookEvent, WebhookParseError
from app.services.reconciliation import ReconciliationEngine
from app.utils.money import paise_to_rupees


class RazorpayFetchError(Exception):
    """Base exception for Razorpay fetch errors."""

    def __init__(
        self,
        message: str = "Razorpay API request failed.",
        *,
        status_code: int | None = None,
        code: str = "RAZORPAY_FETCH_ERROR",
    ) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.code = code


class RazorpayFetchExhausted(RazorpayFetchError):
    """Raised when retryable Razorpay errors exhaust maximum retry attempts."""

    def __init__(
        self,
        message: str = "Razorpay API retries exhausted.",
        *,
        status_code: int | None = None,
        code: str = "RAZORPAY_FETCH_EXHAUSTED",
    ) -> None:
        super().__init__(message, status_code=status_code, code=code)


def _is_retryable_razorpay_error(exc: BaseException) -> bool:
    """Retry only transient network failures, 429 rate limits, and 5xx server responses."""
    if isinstance(exc, httpx.RequestError):
        return True
    if isinstance(exc, httpx.HTTPStatusError):
        status_code = exc.response.status_code
        return status_code == 429 or status_code >= 500
    return False


def _client_error_code(status_code: int) -> str:
    if status_code == 400:
        return "RAZORPAY_BAD_REQUEST"
    if status_code == 401:
        return "RAZORPAY_UNAUTHORIZED"
    if status_code == 403:
        return "RAZORPAY_FORBIDDEN"
    return "RAZORPAY_CLIENT_ERROR"


def _is_transient_refund_fetch_error(error: BaseException) -> bool:
    if isinstance(error, httpx.HTTPStatusError):
        status = error.response.status_code
        return status == 429 or 500 <= status < 600
    return isinstance(error, (httpx.TimeoutException, httpx.NetworkError, httpx.RemoteProtocolError))


def _razorpay_month(timestamp: datetime) -> date:
    if timestamp.tzinfo is None:  # SQLite returns stored UTC times without an offset.
        timestamp = timestamp.replace(tzinfo=UTC)
    return timestamp.astimezone(ZoneInfo("Asia/Kolkata")).date().replace(day=1)


def _normalize_settlement(item: dict[str, Any]) -> NormalizedSettlement:
    """Razorpay settlement entity (integer paise) to a normalized rupee record."""
    amount_inr = paise_to_rupees(item.get("amount", 0))
    fees_inr = paise_to_rupees(item.get("fees", 0))
    tax_inr = paise_to_rupees(item.get("tax", 0))
    created_ts = item.get("created_at")
    return NormalizedSettlement(
        gateway_name=RazorpayClient.gateway_name,
        settlement_id=cast(str, item.get("id")),
        amount=amount_inr,
        gross_amount=amount_inr + fees_inr + tax_inr,
        fees=fees_inr,
        tax=tax_inr,
        utr=item.get("utr"),
        status=item.get("status", "processed"),
        settlement_created_at=datetime.fromtimestamp(created_ts, UTC) if created_ts else datetime.now(UTC),
        raw_payload=item,
    )


class RazorpayClient(GatewayAdapter):
    gateway_name = "razorpay"

    def __init__(self, session: AsyncSession):
        self.session = session
        self.settlement_repo = SettlementRepository(session)
        self.bank_repo = BankRepository(session)
        self.recon_repo = ReconciliationRepository(session)
        self.adjustment_repo = AdjustmentRepository(session)
        self.engine = ReconciliationEngine(self.recon_repo)
        self.base_url = "https://api.razorpay.com/v1"

    async def _fetch_settlements_page(
        self,
        client: httpx.AsyncClient,
        count: int = 100,
        skip: int = 0,
    ) -> dict[str, Any]:
        """Fetches a single page of settlements with retry backoff on transient errors only."""
        max_attempts = max(1, settings.RAZORPAY_FETCH_MAX_RETRIES)
        try:
            async for attempt in AsyncRetrying(
                reraise=True,
                stop=stop_after_attempt(max_attempts),
                wait=wait_exponential_jitter(initial=1, max=10, jitter=1),
                retry=retry_if_exception(_is_retryable_razorpay_error),
            ):
                with attempt:
                    resp = await client.get(
                        f"{self.base_url}/settlements",
                        params={"count": count, "skip": skip},
                        auth=(settings.RAZORPAY_KEY_ID, resolve_secret(settings.RAZORPAY_KEY_SECRET)),
                        timeout=10.0,
                    )
                    if resp.status_code == 429:
                        logger.warning(
                            "razorpay_rate_limited_retrying",
                            skip=skip,
                            attempt=attempt.retry_state.attempt_number,
                        )
                    resp.raise_for_status()
                    try:
                        payload = resp.json()
                    except ValueError as exc:
                        logger.error(
                            "razorpay_fetch_invalid_json",
                            status_code=resp.status_code,
                            skip=skip,
                            error=str(exc),
                        )
                        raise RazorpayFetchError(
                            "Invalid JSON response from Razorpay.",
                            status_code=502,
                            code="RAZORPAY_INVALID_RESPONSE",
                        ) from exc

                    items = payload.get("items") if isinstance(payload, dict) else None
                    if not isinstance(items, list) or any(not isinstance(item, dict) for item in items):
                        logger.error(
                            "razorpay_fetch_invalid_payload",
                            status_code=resp.status_code,
                            skip=skip,
                        )
                        raise RazorpayFetchError(
                            "Invalid settlements response from Razorpay: missing or malformed 'items' list.",
                            status_code=502,
                            code="RAZORPAY_INVALID_RESPONSE",
                        )
                    return payload
        except httpx.HTTPStatusError as exc:
            status_code = exc.response.status_code
            if _is_retryable_razorpay_error(exc):
                logger.error(
                    "razorpay_fetch_retries_exhausted",
                    status_code=status_code,
                    attempts=max_attempts,
                    skip=skip,
                    error=str(exc),
                )
                error_code = "RAZORPAY_API_RATE_LIMIT" if status_code == 429 else "RAZORPAY_FETCH_EXHAUSTED"
                raise RazorpayFetchExhausted(
                    f"Razorpay API failed after {max_attempts} attempts (HTTP {status_code}).",
                    status_code=status_code,
                    code=error_code,
                ) from exc

            logger.error(
                "razorpay_fetch_client_error",
                status_code=status_code,
                skip=skip,
                error=str(exc),
            )
            raise RazorpayFetchError(
                f"Razorpay API rejected request with HTTP {status_code}. Check Razorpay API credentials and parameters.",
                status_code=status_code,
                code=_client_error_code(status_code),
            ) from exc
        except httpx.RequestError as exc:
            logger.error(
                "razorpay_fetch_network_exhausted",
                attempts=max_attempts,
                skip=skip,
                error=str(exc),
            )
            raise RazorpayFetchExhausted(
                f"Razorpay API unreachable after {max_attempts} attempts: {exc}",
                status_code=502,
                code="RAZORPAY_NETWORK_ERROR",
            ) from exc

        raise RazorpayFetchError("Unexpected empty retry outcome from Razorpay client.")

    @retry(
        reraise=True,
        stop=stop_after_attempt(5),
        wait=wait_exponential(multiplier=1, min=1, max=10),
        retry=retry_if_exception(_is_transient_refund_fetch_error),
    )
    async def _fetch_refunds_page(
        self,
        client: httpx.AsyncClient,
        count: int,
        skip: int,
        *,
        settlement_month: date | None = None,
    ) -> list[dict[str, Any]]:
        endpoint = "refunds"
        params = {"count": count, "skip": skip}
        if settlement_month is not None:
            endpoint = "settlements/recon/combined"
            params.update(year=settlement_month.year, month=settlement_month.month)
        response = await client.get(
            f"{self.base_url}/{endpoint}",
            params=params,
            auth=(settings.RAZORPAY_KEY_ID, resolve_secret(settings.RAZORPAY_KEY_SECRET)),
            timeout=10.0,
        )
        response.raise_for_status()
        try:
            payload = response.json()
        except ValueError as error:
            raise RazorpayFetchError("Invalid JSON response from Razorpay") from error
        items = payload.get("items") if isinstance(payload, dict) else None
        if not isinstance(items, list) or len(items) > count or any(not isinstance(item, dict) for item in items):
            raise RazorpayFetchError("Invalid refunds response from Razorpay")
        return items

    async def fetch_refunds(self, count_limit: int = 100) -> list[dict[str, Any]]:
        """Read and validate a bounded window of INR refund records before writing any rows."""
        if not settings.RAZORPAY_KEY_ID or settings.RAZORPAY_KEY_ID.startswith("rzp_test_sample"):
            return []

        records = []
        offset = 0
        async with httpx.AsyncClient() as client:
            while offset < count_limit:
                page_size = min(100, count_limit - offset)
                items = await self._fetch_refunds_page(client, count=page_size, skip=offset)
                for item in items:
                    refund = RazorpayRefundPayload.model_validate(item)
                    if refund.currency == "INR":
                        records.append(refund.to_record(item))
                if len(items) < page_size:
                    break
                offset += len(items)
        return records

    async def sync_refunds(
        self,
        count_limit: int = 100,
        *,
        settlements: Sequence[RazorpaySettlement] | None = None,
    ) -> int:
        if not settings.RAZORPAY_KEY_ID or settings.RAZORPAY_KEY_ID.startswith("rzp_test_sample"):
            return 0
        refunds = await self.fetch_refunds(count_limit)

        # Every provider call happens before the first write: writing takes the ledger freeze lock until
        # commit, and a sign-off must not wait behind HTTP retries.
        links: dict[str, str] = {}
        oldest_unlinked = await self._oldest_unlinked_after_sync(refunds)
        if oldest_unlinked is not None:
            all_settlements = settlements if settlements is not None else await self.settlement_repo.get_all()
            try:
                links = await self._fetch_refund_links(all_settlements, _razorpay_month(oldest_unlinked))
            except Exception:
                await self._store_refunds(refunds)  # keep what was fetched even if the report call fails
                raise

        await self._store_refunds(refunds)
        for refund_id, settlement_id in links.items():
            await self.settlement_repo.link_refund(refund_id, settlement_id)
        return len(refunds)

    async def _store_refunds(self, refunds: list[dict[str, Any]]) -> None:
        for refund in refunds:
            await self.settlement_repo.upsert_refund(refund)

    async def _oldest_unlinked_after_sync(self, refunds: list[dict[str, Any]]) -> datetime | None:
        """Oldest processed refund that will still have no payout once the fetched ones are stored."""
        linked = await self.settlement_repo.get_linked_refund_ids([refund["refund_id"] for refund in refunds])
        candidates = [
            refund["processed_at"]
            for refund in refunds
            if refund["status"] == "processed" and refund["refund_id"] not in linked
        ]
        stored = await self.settlement_repo.oldest_unlinked_processed_refund()
        if stored is not None:
            # SQLite returns stored UTC times without an offset.
            candidates.append(stored if stored.tzinfo is not None else stored.replace(tzinfo=UTC))
        return min(candidates, default=None)

    async def _fetch_refund_links(self, settlements: Sequence[RazorpaySettlement], start_month: date) -> dict[str, str]:
        """Refund id to payout id, as attested by the settlement report. Reads from Razorpay only."""
        # Only the settlement report attests which payout absorbed a refund.
        known_payouts = {
            item.settlement_id: _razorpay_month(item.settlement_created_at)
            for item in settlements
            if item.is_test_mode == settings.IS_TEST_MODE
        }
        months = {month for month in known_payouts.values() if month >= start_month}
        if not months:
            return {}
        links: dict[str, set[str]] = {}
        async with httpx.AsyncClient() as client:
            for month in sorted(months):
                offset = 0
                while True:
                    page = await self._fetch_refunds_page(client, 1000, offset, settlement_month=month)
                    for row in page:
                        refund_id = row.get("entity_id")
                        settlement_id = row.get("settlement_id")
                        if (
                            row.get("type") == "refund"
                            and row.get("settled") is True
                            and row.get("currency") == "INR"
                            and isinstance(refund_id, str)
                            and isinstance(settlement_id, str)
                        ):
                            links.setdefault(refund_id, set()).add(settlement_id)
                    if len(page) < 1000:
                        break
                    offset += len(page)

        return {
            refund_id: settlement_id
            for refund_id, settlement_ids in links.items()
            if len(settlement_ids) == 1
            for settlement_id in settlement_ids
            if settlement_id in known_payouts
        }

    async def fetch_settlements(self, count_limit: int = 100) -> list[NormalizedSettlement]:
        """Pull settlements from the Razorpay API as normalized records. Empty without live credentials."""
        records: list[NormalizedSettlement] = []
        # If dummy keys or test mode without live credentials, skip external API call and reconcile DB records
        if not settings.RAZORPAY_KEY_ID or settings.RAZORPAY_KEY_ID.startswith("rzp_test_sample"):
            return records
        async with httpx.AsyncClient() as client:
            skip = 0
            page_size = min(count_limit, 100)
            while True:
                data = await self._fetch_settlements_page(client, count=page_size, skip=skip)
                items = data.get("items", [])
                if not items:
                    break
                records.extend(_normalize_settlement(item) for item in items)
                if len(items) < page_size or len(records) >= count_limit:
                    break
                skip += len(items)
        return records

    def verify_webhook(self, raw_body: bytes, signature: str) -> bool:
        """Check X-Razorpay-Signature (HMAC SHA-256 of the raw body) in constant time."""
        return verify_razorpay_signature(raw_body, signature, resolve_secret(settings.RAZORPAY_WEBHOOK_SECRET))

    def parse_webhook_event(self, raw_body: bytes) -> WebhookEvent:
        try:
            payload = json.loads(raw_body.decode("utf-8"))
        except (ValueError, UnicodeError) as exc:
            raise WebhookParseError("Webhook body is not valid JSON.") from exc
        if not isinstance(payload, dict):
            raise WebhookParseError("Webhook body must be an object.")
        event_id = payload.get("id") or payload.get("event_id") or hashlib.sha256(raw_body).hexdigest()
        event_type = payload.get("event", "unknown")
        if not isinstance(event_id, str) or not isinstance(event_type, str):
            raise WebhookParseError("Invalid webhook event metadata.")
        body = payload.get("payload")
        entity = body.get("settlement", {}).get("entity") if isinstance(body, dict) else None
        settlement = None
        if entity:
            if not isinstance(entity, dict):
                raise WebhookParseError("Settlement entity must be an object.")
            settlement_id = entity.get("id")
            if settlement_id is not None and (not isinstance(settlement_id, str) or len(settlement_id) > 64):
                raise WebhookParseError("Invalid settlement ID.")
            settlement = _normalize_settlement(
                {**entity, "id": settlement_id or f"setl_{hashlib.sha256(event_id.encode()).hexdigest()[:59]}"}
            )
        elif event_type == "settlement.processed":
            raise WebhookParseError("Settlement events require an entity.")
        return WebhookEvent(
            gateway_name=self.gateway_name,
            event_id=event_id,
            event_type=event_type,
            settlement=settlement,
            payload=payload,
        )

    async def sync_adjustments(self, settlements: Sequence[RazorpaySettlement]) -> set[str]:
        """Store the report's adjustment rows for these payouts; returns the settlements that have any."""
        if not settings.RAZORPAY_KEY_ID or settings.RAZORPAY_KEY_ID.startswith("rzp_test_sample"):
            return set()
        known = {item.settlement_id for item in settlements if item.is_test_mode == settings.IS_TEST_MODE}
        months = {_razorpay_month(item.settlement_created_at) for item in settlements if item.settlement_id in known}
        records: list[tuple[dict[str, Any], str | None]] = []
        async with httpx.AsyncClient() as client:
            for month in sorted(months):
                offset = 0
                while True:
                    page = await self._fetch_refunds_page(client, 1000, offset, settlement_month=month)
                    for row in page:
                        if (
                            row.get("type") == "adjustment"
                            and row.get("settled") is True
                            and row.get("currency") == "INR"
                            and row.get("settlement_id") in known
                        ):
                            adjustment = RazorpayReportAdjustment.model_validate(row)
                            records.append((adjustment.to_record(row), adjustment.dispute_id))
                    if len(page) < 1000:
                        break
                    offset += len(page)

        # Everything is fetched and validated before the first write.
        affected = set()
        for record, dispute_id in records:
            await self.adjustment_repo.upsert(record)
            if dispute_id:
                await self.adjustment_repo.link_dispute(dispute_id, record["settlement_id"])
            affected.add(record["settlement_id"])
        return affected

    async def sync_settlements(
        self,
        count_limit: int = 100,
        batch_id: str = "default",
    ) -> RazorpaySyncResponse:
        """Pulls settlements from Razorpay API or test mode fixtures, upserts, and triggers reconciliation."""
        newly_inserted = 0
        updated_count = 0
        settlement_records = await self.fetch_settlements(count_limit)
        total_fetched = len(settlement_records)

        # The settlement fetch is done; serialize the upserts with other writers of the batch.
        # Freeze lock before batch lock, the same order as sign-off, so the two cannot deadlock.
        await lock_ledger_freeze(self.session)
        await lock_batch(self.session, batch_id)

        # Save to database
        for settlement in settlement_records:
            setl, created = await self.settlement_repo.upsert_settlement(
                settlement.to_record(is_test_mode=settings.IS_TEST_MODE)
            )
            if created:
                newly_inserted += 1
            elif created is not None:
                updated_count += 1

        # sync_refunds calls Razorpay with retries, so commit first and do not hold the lock while it waits.
        await self.session.commit()
        all_settlements = await self.settlement_repo.get_all()
        try:
            await self.sync_refunds(count_limit, settlements=all_settlements)
        except (httpx.HTTPError, RazorpayFetchError, ValidationError) as error:
            logger.warning("razorpay_refund_sync_failed", error_type=type(error).__name__)
        fetched_ids = {record.settlement_id for record in settlement_records}
        try:
            await self.sync_adjustments([s for s in all_settlements if s.settlement_id in fetched_ids])
        # ValueError covers validation failures and a row that conflicts with a stored payment ID.
        except (httpx.HTTPError, RazorpayFetchError, ValueError) as error:
            logger.warning("razorpay_adjustment_sync_failed", error_type=type(error).__name__)

        # Take the lock again and re-read, so the reconcile sees whatever other writers committed meanwhile.
        await self.session.commit()
        await lock_batch(self.session, batch_id)
        all_settlements = await self.settlement_repo.get_all()

        # Trigger reconciliation on active bank batch
        bank_txs = await self.bank_repo.get_all_by_batch(batch_id)
        reconciliation_triggered = False
        if bank_txs and all_settlements:
            try:
                await self.engine.reconcile_batch(
                    bank_transactions=bank_txs,
                    settlements=all_settlements,
                    batch_id=batch_id,
                )
                reconciliation_triggered = True
            except BatchLockedError:
                # Settlements are stored, but a signed-off period is never re-matched.
                logger.warning("razorpay_sync_reconciliation_skipped_batch_locked", batch_id=batch_id)

        return RazorpaySyncResponse(
            fetched_count=total_fetched,
            newly_inserted=newly_inserted,
            updated_count=updated_count,
            reconciliation_triggered=reconciliation_triggered,
        )
