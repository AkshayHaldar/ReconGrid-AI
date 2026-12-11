"""Dispute and failed-settlement webhooks re-decide the ledger rows of the affected payout."""

import hashlib
import hmac
import json
from datetime import UTC, datetime
from decimal import Decimal

from httpx import ASGITransport

from app.api.v1 import webhooks
from app.core.config import settings
from app.main import app
from app.models.bank_transaction import BankTransaction
from app.models.razorpay_settlement import RazorpaySettlement
from app.repositories.reconciliation_repo import ReconciliationRepository
from app.repositories.settlement_repo import SettlementRepository
from app.services.reconciliation import ReconciliationEngine
from tests.api_client import authenticated_client

NOW = datetime.now(UTC)


def signed(event_id, event_type, payload):
    body = json.dumps({"id": event_id, "event": event_type, "payload": payload}).encode()
    signature = hmac.new(settings.RAZORPAY_WEBHOOK_SECRET.encode(), body, hashlib.sha256).hexdigest()
    return {"content": body, "headers": {"X-Razorpay-Signature": signature, "Content-Type": "application/json"}}


async def seed(bank_amount):
    """One bank credit on the payout's UTR, reconciled once."""
    async with webhooks.async_session_factory() as db:
        db.add(
            RazorpaySettlement(
                settlement_id="setl_disputed",
                amount=Decimal("97640.00"),
                gross_amount=Decimal("100000.00"),
                fees=Decimal("2000.00"),
                tax=Decimal("360.00"),
                utr="UTRDISPUTE001",
                settlement_created_at=NOW,
                raw_payload={},
            )
        )
        bank = BankTransaction(
            batch_id="default",
            row_hash="adjustment-seed-row",
            date=NOW,
            description="NEFT RAZORPAY",
            utr="UTRDISPUTE001",
            amount=Decimal(bank_amount),
            direction="CREDIT",
            raw_csv_row={},
        )
        db.add(bank)
        await db.flush()
        settlements = await SettlementRepository(db).get_all()
        await ReconciliationEngine(ReconciliationRepository(db)).reconcile_batch([bank], settlements)
        await db.commit()


async def active_row():
    async with webhooks.async_session_factory() as db:
        logs, total = await ReconciliationRepository(db).get_active_logs(batch_id="default")
        assert total == 1
        return logs[0]


def dispute_payload(**overrides):
    entity = {
        "id": "disp_hook",
        "payment_id": "pay_hook",
        "amount": 70000,
        "currency": "INR",
        "status": "open",
        "created_at": 1_790_000_000,
        "settlement_id": "setl_disputed",
        **overrides,
    }
    return {"dispute": {"entity": entity}}


async def test_dispute_webhook_explains_a_short_payout_and_lists_it_on_the_record():
    await seed("96940.00")
    assert (await active_row()).match_status == "EXCEPTION"

    async with authenticated_client(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/api/v1/webhooks/razorpay",
            **signed("evt_dispute", "payment.dispute.created", dispute_payload()),
        )
        assert response.json()["data"]["action_taken"] == "RECONCILIATION_QUEUED"
        records = (await client.get("/api/v1/reconciliation/default/records")).json()["data"]["records"]

    row = await active_row()
    assert (row.match_status, row.diagnostic_type) == ("MATCHED", "DISPUTE_HOLDBACK")
    assert "disp_hook" in row.diagnostic_note
    assert [(item["adjustment_id"], item["amount"]) for item in records[0]["rzp_adjustments"]] == [
        ("disp_hook", "700.00")
    ]


async def test_dispute_without_a_known_payout_is_stored_and_leaves_the_ledger_alone():
    await seed("96940.00")
    before = await active_row()

    async with authenticated_client(transport=ASGITransport(app=app), base_url="http://test") as client:
        await client.post(
            "/api/v1/webhooks/razorpay",
            **signed("evt_unlinked", "payment.dispute.created", dispute_payload(settlement_id=None)),
        )
        recent = (await client.get("/api/v1/webhooks/recent")).json()["data"]

    assert recent[0]["processing_status"] == "PROCESSED"
    assert (await active_row()).id == before.id


async def test_failed_settlement_turns_a_matched_credit_into_an_exception():
    await seed("97640.00")
    assert (await active_row()).match_status == "MATCHED"
    entity = {
        "id": "setl_disputed",
        "amount": 9764000,
        "fees": 200000,
        "tax": 36000,
        "utr": "UTRDISPUTE001",
        "status": "failed",
        "created_at": int(NOW.timestamp()),
    }

    async with authenticated_client(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/api/v1/webhooks/razorpay",
            **signed("evt_failed", "settlement.failed", {"settlement": {"entity": entity}}),
        )
        assert response.status_code == 200

    row = await active_row()
    assert row.match_status == "EXCEPTION"
    assert "failed" in row.diagnostic_note


async def test_malformed_dispute_is_rejected():
    async with authenticated_client(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/api/v1/webhooks/razorpay",
            **signed("evt_bad", "payment.dispute.created", dispute_payload(amount="1000")),
        )
    assert response.status_code == 400
