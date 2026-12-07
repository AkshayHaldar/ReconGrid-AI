"""Operator retry of FAILED webhook events."""

import asyncio
import hashlib
import hmac
import json
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select

from app import worker
from app.api.v1 import webhooks
from app.core.config import settings
from app.main import app
from app.models.razorpay_settlement import RazorpaySettlement
from app.models.webhook_event import ProcessedWebhookEvent


def payload(event_id="evt_retry"):
    entity = {"id": "setl_retry", "amount": 10000, "fees": 100, "tax": 18}
    return {"id": event_id, "event": "settlement.processed", "payload": {"settlement": {"entity": entity}}}


async def add_event(status, event_id="evt_retry"):
    long_ago = datetime.now(UTC) - timedelta(hours=1)
    async with webhooks.async_session_factory() as db:
        db.add(
            ProcessedWebhookEvent(
                razorpay_event_id=event_id,
                event_type="settlement.processed",
                processing_status=status,
                payload=payload(event_id),
                received_at=long_ago,
                updated_at=long_ago,
            )
        )
        await db.commit()


async def stored_status(event_id="evt_retry"):
    async with webhooks.async_session_factory() as db:
        return await db.scalar(
            select(ProcessedWebhookEvent.processing_status).where(ProcessedWebhookEvent.razorpay_event_id == event_id)
        )


async def settlement_count():
    async with webhooks.async_session_factory() as db:
        return await db.scalar(select(func.count()).select_from(RazorpaySettlement))


@pytest.fixture
async def client():
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c


async def retry(client, event_id="evt_retry"):
    return await client.post(f"/api/v1/webhooks/{event_id}/retry")


async def test_failed_delivery_is_reconciled_by_a_retry(client, monkeypatch):
    engine = AsyncMock(side_effect=[RuntimeError("synthetic failure"), []])
    monkeypatch.setattr(webhooks.BankRepository, "get_all_by_batch", AsyncMock(return_value=[object()]))
    monkeypatch.setattr(webhooks.ReconciliationEngine, "reconcile_batch", engine)
    body = json.dumps(payload()).encode()
    signature = hmac.new(settings.RAZORPAY_WEBHOOK_SECRET.encode(), body, hashlib.sha256).hexdigest()
    await client.post("/api/v1/webhooks/razorpay", content=body, headers={"X-Razorpay-Signature": signature})
    assert (await stored_status(), await settlement_count()) == ("FAILED", 0)

    response = await retry(client)

    assert response.status_code == 200
    assert response.json()["data"] == {
        "status": "queued",
        "event_id": "evt_retry",
        "action_taken": "RECONCILIATION_QUEUED",
    }
    assert (await stored_status(), await settlement_count()) == ("PROCESSED", 1)
    assert engine.await_count == 2


async def test_a_retry_that_fails_again_can_be_retried(client, monkeypatch):
    monkeypatch.setattr(webhooks.BankRepository, "get_all_by_batch", AsyncMock(return_value=[object()]))
    monkeypatch.setattr(
        webhooks.ReconciliationEngine, "reconcile_batch", AsyncMock(side_effect=RuntimeError("still broken"))
    )
    await add_event("FAILED")

    for _ in range(2):
        assert (await retry(client)).status_code == 200
        assert (await stored_status(), await settlement_count()) == ("FAILED", 0)


@pytest.mark.parametrize("status", ["PROCESSED", "QUEUED", "REJECTED_SIGNATURE", "REJECTED_MALFORMED"])
async def test_only_failed_events_can_be_retried(client, monkeypatch, status):
    reconcile = AsyncMock()
    monkeypatch.setattr(webhooks, "reconcile_webhook_event", reconcile)
    await add_event(status)

    response = await retry(client)

    assert response.status_code == 409
    assert status in response.json()["error"]["message"]
    assert await stored_status() == status
    reconcile.assert_not_awaited()


async def test_unknown_event_is_not_found(client):
    response = await retry(client, "evt_missing")
    assert response.status_code == 404
    assert response.json()["error"]["message"] == "Webhook event not found"


async def test_event_id_with_a_slash_can_be_retried(client, monkeypatch):
    reconcile = AsyncMock()
    monkeypatch.setattr(webhooks, "reconcile_webhook_event", reconcile)
    await add_event("FAILED", "evt/with/slash")

    assert (await retry(client, "evt%2Fwith%2Fslash")).status_code == 200
    reconcile.assert_awaited_once_with("evt/with/slash")


async def test_simultaneous_retries_queue_the_event_once(client, monkeypatch):
    reconcile = AsyncMock()
    monkeypatch.setattr(webhooks, "reconcile_webhook_event", reconcile)
    await add_event("FAILED")

    responses = await asyncio.gather(*(retry(client) for _ in range(4)))

    assert sorted(response.status_code for response in responses) == [200, 409, 409, 409]
    reconcile.assert_awaited_once_with("evt_retry")
    assert await stored_status() == "QUEUED"


async def test_retry_is_left_to_the_worker_when_inline_reconcile_is_off(client, monkeypatch):
    monkeypatch.setattr(settings, "WEBHOOK_INLINE_RECONCILE", False)
    await add_event("FAILED")

    assert (await retry(client)).status_code == 200
    assert (await stored_status(), await settlement_count()) == ("QUEUED", 0)

    assert await worker.drain_once() == 1
    assert (await stored_status(), await settlement_count()) == ("PROCESSED", 1)


async def test_retry_restarts_the_stale_timer(client, monkeypatch):
    """With inline reconcile on, the worker leaves a just retried event to the API's own task."""
    monkeypatch.setattr(webhooks, "reconcile_webhook_event", AsyncMock())
    await add_event("FAILED")

    assert (await retry(client)).status_code == 200

    assert await worker.queued_event_ids(stale_after=60) == []
    assert await worker.queued_event_ids(stale_after=0) == ["evt_retry"]
