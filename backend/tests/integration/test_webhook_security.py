"""Integration tests for Razorpay Webhook HMAC security and deduplication."""

import hashlib
import hmac
import json
import time

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select

from app.api.v1 import webhooks
from app.core.config import settings
from app.main import app
from app.models.webhook_event import ProcessedWebhookEvent


def compute_signature(payload_bytes: bytes, secret: str) -> str:
    return hmac.new(key=secret.encode("utf-8"), msg=payload_bytes, digestmod=hashlib.sha256).hexdigest()


@pytest.mark.asyncio
async def test_webhook_valid_signature_and_deduplication():
    payload = {
        "entity": "event",
        "account_id": "acc_test",
        "event": "settlement.processed",
        "id": "evt_test_sec_001",
        "payload": {
            "settlement": {
                "entity": {
                    "id": "setl_sec_001",
                    "amount": 9820000,
                    "fees": 152542,
                    "tax": 27458,
                    "utr": "CMS002938491999",
                    "status": "processed",
                }
            }
        },
    }
    payload_bytes = json.dumps(payload).encode("utf-8")
    sig = compute_signature(payload_bytes, settings.RAZORPAY_WEBHOOK_SECRET)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        # First call with valid signature
        resp1 = await client.post(
            "/api/v1/webhooks/razorpay",
            content=payload_bytes,
            headers={"X-Razorpay-Signature": sig, "Content-Type": "application/json"},
        )
        assert resp1.status_code == 200
        data1 = resp1.json()
        assert data1["success"] is True
        assert data1["data"]["action_taken"] == "RECONCILIATION_QUEUED"
        assert data1["data"]["status"] == "queued"

        # Duplicate delivery with same event_id
        resp2 = await client.post(
            "/api/v1/webhooks/razorpay",
            content=payload_bytes,
            headers={"X-Razorpay-Signature": sig, "Content-Type": "application/json"},
        )
        assert resp2.status_code == 200
        data2 = resp2.json()
        assert data2["data"]["action_taken"] == "DUPLICATE_IGNORED"


@pytest.mark.asyncio
async def test_webhook_invalid_signature_rejected():
    payload_bytes = b'{"event":"settlement.processed","id":"evt_fake"}'
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.post(
            "/api/v1/webhooks/razorpay",
            content=payload_bytes,
            headers={"X-Razorpay-Signature": "invalid_signature_hash"},
        )
        assert resp.status_code == 400


@pytest.mark.asyncio
async def test_webhook_oversized_body_rejected_with_413(monkeypatch):
    monkeypatch.setattr(settings, "WEBHOOK_MAX_BODY_BYTES", 256)
    payload_bytes = b'{"event":"settlement.processed","pad":"' + b"x" * 300 + b'"}'
    sig = compute_signature(payload_bytes, settings.RAZORPAY_WEBHOOK_SECRET)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.post(
            "/api/v1/webhooks/razorpay",
            content=payload_bytes,
            headers={"X-Razorpay-Signature": sig, "Content-Type": "application/json"},
        )
        assert resp.status_code == 413
    async with webhooks.async_session_factory() as db:
        count = await db.scalar(select(func.count()).select_from(ProcessedWebhookEvent))
    assert count == 0


@pytest.mark.asyncio
async def test_webhook_oversized_stream_without_content_length_rejected_with_413(monkeypatch):
    monkeypatch.setattr(settings, "WEBHOOK_MAX_BODY_BYTES", 200)

    async def body_chunks():
        for _ in range(5):
            yield b"a" * 60

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.post(
            "/api/v1/webhooks/razorpay",
            content=body_chunks(),
            headers={"X-Razorpay-Signature": "bad", "Content-Type": "application/json"},
        )
        assert resp.status_code == 413


@pytest.mark.asyncio
async def test_webhook_fresh_timestamp_accepted(monkeypatch):
    monkeypatch.setattr(settings, "WEBHOOK_REPLAY_WINDOW_SECONDS", 300)
    payload = {
        "id": "evt_fresh_ts_001",
        "event": "settlement.processed",
        "created_at": int(time.time()),
        "payload": {
            "settlement": {"entity": {"id": "setl_fresh_ts_001", "amount": 10000, "fees": 100, "utr": "UTR_FRESH"}}
        },
    }
    payload_bytes = json.dumps(payload).encode("utf-8")
    sig = compute_signature(payload_bytes, settings.RAZORPAY_WEBHOOK_SECRET)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.post(
            "/api/v1/webhooks/razorpay",
            content=payload_bytes,
            headers={"X-Razorpay-Signature": sig, "Content-Type": "application/json"},
        )
        assert resp.status_code == 200
        assert resp.json()["data"]["action_taken"] == "RECONCILIATION_QUEUED"


@pytest.mark.asyncio
async def test_webhook_stale_timestamp_rejected(monkeypatch):
    monkeypatch.setattr(settings, "WEBHOOK_REPLAY_WINDOW_SECONDS", 300)
    payload = {
        "id": "evt_stale_ts_001",
        "event": "settlement.processed",
        "created_at": int(time.time()) - 600,
        "payload": {
            "settlement": {"entity": {"id": "setl_stale_ts_001", "amount": 10000, "fees": 100, "utr": "UTR_STALE"}}
        },
    }
    payload_bytes = json.dumps(payload).encode("utf-8")
    sig = compute_signature(payload_bytes, settings.RAZORPAY_WEBHOOK_SECRET)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.post(
            "/api/v1/webhooks/razorpay",
            content=payload_bytes,
            headers={"X-Razorpay-Signature": sig, "Content-Type": "application/json"},
        )
        assert resp.status_code == 400
        assert "replay window" in resp.json()["error"]["message"]


@pytest.mark.asyncio
async def test_webhook_future_timestamp_rejected(monkeypatch):
    monkeypatch.setattr(settings, "WEBHOOK_REPLAY_WINDOW_SECONDS", 300)
    payload = {
        "id": "evt_future_ts_001",
        "event": "settlement.processed",
        "created_at": int(time.time()) + 600,
        "payload": {
            "settlement": {"entity": {"id": "setl_future_ts_001", "amount": 10000, "fees": 100, "utr": "UTR_FUTURE"}}
        },
    }
    payload_bytes = json.dumps(payload).encode("utf-8")
    sig = compute_signature(payload_bytes, settings.RAZORPAY_WEBHOOK_SECRET)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.post(
            "/api/v1/webhooks/razorpay",
            content=payload_bytes,
            headers={"X-Razorpay-Signature": sig, "Content-Type": "application/json"},
        )
        assert resp.status_code == 400
        assert "replay window" in resp.json()["error"]["message"]


@pytest.mark.asyncio
async def test_webhook_invalid_timestamp_type_rejected():
    payload = {
        "id": "evt_bool_ts_001",
        "event": "settlement.processed",
        "created_at": True,
        "payload": {
            "settlement": {"entity": {"id": "setl_bool_ts_001", "amount": 10000, "fees": 100, "utr": "UTR_BOOL"}}
        },
    }
    payload_bytes = json.dumps(payload).encode("utf-8")
    sig = compute_signature(payload_bytes, settings.RAZORPAY_WEBHOOK_SECRET)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.post(
            "/api/v1/webhooks/razorpay",
            content=payload_bytes,
            headers={"X-Razorpay-Signature": sig, "Content-Type": "application/json"},
        )
        assert resp.status_code == 400


@pytest.mark.asyncio
async def test_webhook_replay_check_disabled_when_window_zero(monkeypatch):
    monkeypatch.setattr(settings, "WEBHOOK_REPLAY_WINDOW_SECONDS", 0)
    payload = {
        "id": "evt_old_allowed_001",
        "event": "settlement.processed",
        "created_at": int(time.time()) - 86_400,
        "payload": {
            "settlement": {"entity": {"id": "setl_old_allowed_001", "amount": 10000, "fees": 100, "utr": "UTR_OLD"}}
        },
    }
    payload_bytes = json.dumps(payload).encode("utf-8")
    sig = compute_signature(payload_bytes, settings.RAZORPAY_WEBHOOK_SECRET)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.post(
            "/api/v1/webhooks/razorpay",
            content=payload_bytes,
            headers={"X-Razorpay-Signature": sig, "Content-Type": "application/json"},
        )
        assert resp.status_code == 200
