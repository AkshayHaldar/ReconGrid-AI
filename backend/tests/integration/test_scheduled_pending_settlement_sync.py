"""Scheduled settlement sync retries and expires pending rows across batches."""

import asyncio
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import func, select

from app import worker
from app.api.v1 import webhooks
from app.core.config import settings
from app.models.bank_transaction import BankTransaction
from app.models.reconciliation_log import ReconciliationBatch, ReconciliationLog
from app.repositories.reconciliation_repo import ReconciliationRepository
from app.services.razorpay_client import RazorpayClient, RazorpayFetchError
from app.services.reconciliation import ReconciliationEngine


def settlement_payload(settlement_id: str, utr: str, amount_paise: int) -> dict:
    return {
        "id": settlement_id,
        "amount": amount_paise,
        "fees": 0,
        "tax": 0,
        "utr": utr,
        "status": "processed",
        "created_at": int(datetime.now(UTC).timestamp()),
    }


async def add_pending_row(db_session, batch_id: str) -> tuple[str, str]:
    transaction = BankTransaction(
        date=datetime.now(UTC) - timedelta(days=1),
        amount=Decimal("25000.00"),
        direction="CREDIT",
        utr=f"CMS-{batch_id}",
        description=f"CMS/{batch_id}/PAYOUT",
        row_hash=f"hash-{batch_id}",
        batch_id=batch_id,
    )
    db_session.add(transaction)
    await db_session.flush()
    await ReconciliationEngine(ReconciliationRepository(db_session)).reconcile_batch(
        [transaction], [], batch_id=batch_id
    )
    transaction_id = transaction.id
    utr = transaction.utr
    await db_session.commit()
    return transaction_id, utr


def configure_sync(monkeypatch, client: RazorpayClient, items: list[dict]) -> AsyncMock:
    monkeypatch.setattr(settings, "RAZORPAY_KEY_ID", "rzp_live_scheduled_test")
    fetch = AsyncMock(return_value={"items": items})
    monkeypatch.setattr(client, "_fetch_settlements_page", fetch)
    monkeypatch.setattr(client, "sync_refunds", AsyncMock(return_value=0))
    monkeypatch.setattr(client, "sync_adjustments", AsyncMock(return_value=set()))
    return fetch


@pytest.mark.asyncio
async def test_scheduled_sync_matches_pending_rows_and_fetches_once(db_session, monkeypatch):
    first_id, first_utr = await add_pending_row(db_session, "scheduled_match_a")
    second_id, second_utr = await add_pending_row(db_session, "scheduled_match_b")
    client = RazorpayClient(db_session)
    fetch = configure_sync(
        monkeypatch,
        client,
        [
            settlement_payload("setl_scheduled_match_a", first_utr, 2_500_000),
            settlement_payload("setl_scheduled_match_b", second_utr, 2_500_000),
        ],
    )

    reconciled = await client.sync_pending_settlements()

    assert reconciled == 2
    fetch.assert_awaited_once()
    repo = ReconciliationRepository(db_session)
    assert await repo.get_active_status_map("scheduled_match_a") == {first_id: "MATCHED"}
    assert await repo.get_active_status_map("scheduled_match_b") == {second_id: "MATCHED"}


@pytest.mark.asyncio
async def test_scheduled_sync_expires_pending_rows_when_settlement_fetch_is_empty(db_session, monkeypatch):
    transaction_id, _ = await add_pending_row(db_session, "scheduled_expiry")
    transaction = await db_session.get(BankTransaction, transaction_id)
    assert transaction is not None
    transaction.date = datetime.now(UTC) - timedelta(days=7)
    await db_session.commit()
    client = RazorpayClient(db_session)
    configure_sync(monkeypatch, client, [])

    reconciled = await client.sync_pending_settlements()

    assert reconciled == 1
    active_status = await ReconciliationRepository(db_session).get_active_status_map("scheduled_expiry")
    assert active_status == {transaction_id: "EXCEPTION"}


@pytest.mark.asyncio
async def test_scheduled_sync_skips_locked_batches_and_preserves_pending_row(db_session, monkeypatch):
    transaction_id, _ = await add_pending_row(db_session, "scheduled_locked")
    db_session.add(ReconciliationBatch(batch_id="scheduled_locked", is_locked=True, locked_by="auditor"))
    await db_session.commit()
    client = RazorpayClient(db_session)
    configure_sync(monkeypatch, client, [])

    reconciled = await client.sync_pending_settlements()

    assert reconciled == 0
    assert await ReconciliationRepository(db_session).get_active_status_map("scheduled_locked") == {
        transaction_id: "PENDING_SETTLEMENT_DATA"
    }


@pytest.mark.asyncio
async def test_scheduled_sync_fetch_error_propagates_before_reconciliation(db_session, monkeypatch):
    transaction_id, _ = await add_pending_row(db_session, "scheduled_fetch_error")
    client = RazorpayClient(db_session)
    monkeypatch.setattr(settings, "RAZORPAY_KEY_ID", "rzp_live_scheduled_test")
    fetch = AsyncMock(side_effect=RazorpayFetchError("Invalid API key", status_code=401, code="RAZORPAY_UNAUTHORIZED"))
    monkeypatch.setattr(client, "_fetch_settlements_page", fetch)

    with pytest.raises(RazorpayFetchError):
        await client.sync_pending_settlements()

    fetch.assert_awaited_once()
    assert await ReconciliationRepository(db_session).get_active_status_map("scheduled_fetch_error") == {
        transaction_id: "PENDING_SETTLEMENT_DATA"
    }


@pytest.mark.asyncio
async def test_two_scheduled_workers_do_not_duplicate_active_decisions(db_session, monkeypatch):
    transaction_id, utr = await add_pending_row(db_session, "scheduled_parallel")
    monkeypatch.setattr(settings, "RAZORPAY_KEY_ID", "rzp_live_scheduled_test")
    monkeypatch.setattr(
        RazorpayClient,
        "_fetch_settlements_page",
        AsyncMock(return_value={"items": [settlement_payload("setl_scheduled_parallel", utr, 2_500_000)]}),
    )
    monkeypatch.setattr(RazorpayClient, "sync_refunds", AsyncMock(return_value=0))
    monkeypatch.setattr(RazorpayClient, "sync_adjustments", AsyncMock(return_value=set()))

    async def run_sync() -> int:
        async with webhooks.async_session_factory() as session:
            return await RazorpayClient(session).sync_pending_settlements()

    await asyncio.wait_for(asyncio.gather(run_sync(), run_sync()), timeout=30)

    assert await ReconciliationRepository(db_session).get_active_status_map("scheduled_parallel") == {
        transaction_id: "MATCHED"
    }
    active_count = await db_session.scalar(
        select(func.count())
        .select_from(ReconciliationLog)
        .where(
            ReconciliationLog.batch_id == "scheduled_parallel",
            ReconciliationLog.superseded.is_(False),
        )
    )
    assert active_count == 1


@pytest.mark.asyncio
async def test_worker_runs_scheduled_sync_on_start_and_isolates_its_failure(monkeypatch):
    monkeypatch.setattr(settings, "PENDING_SETTLEMENT_SYNC_ENABLED", True)
    monkeypatch.setattr(settings, "PENDING_SETTLEMENT_SYNC_INTERVAL_SECONDS", 60.0)
    monkeypatch.setattr(worker, "drain_once", AsyncMock(return_value=0))
    stop = asyncio.Event()
    sync = AsyncMock(side_effect=RuntimeError("synthetic sync failure"))

    async def fail_then_stop() -> int:
        stop.set()
        return await sync()

    monkeypatch.setattr(worker, "sync_pending_settlements_once", fail_then_stop)

    await worker.run_worker(stop)

    sync.assert_awaited_once()


@pytest.mark.asyncio
async def test_worker_repeats_scheduled_sync_after_the_configured_interval(monkeypatch):
    monkeypatch.setattr(settings, "PENDING_SETTLEMENT_SYNC_ENABLED", True)
    monkeypatch.setattr(settings, "PENDING_SETTLEMENT_SYNC_INTERVAL_SECONDS", 0.01)
    monkeypatch.setattr(settings, "WEBHOOK_WORKER_POLL_SECONDS", 1.0)
    monkeypatch.setattr(worker, "drain_once", AsyncMock(return_value=0))
    stop = asyncio.Event()
    sync_count = 0

    async def sync_twice() -> int:
        nonlocal sync_count
        sync_count += 1
        if sync_count == 2:
            stop.set()
        return 0

    monkeypatch.setattr(worker, "sync_pending_settlements_once", sync_twice)

    await worker.run_worker(stop)

    assert sync_count == 2
