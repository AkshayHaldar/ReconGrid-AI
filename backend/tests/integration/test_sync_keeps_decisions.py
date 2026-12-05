"""Gateway sync and webhook reconciliation must not redo decisions a person already made."""

import hashlib
import hmac
import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from unittest.mock import AsyncMock

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.api.v1 import webhooks
from app.core.config import settings
from app.main import app
from app.models.bank_transaction import BankTransaction
from app.models.razorpay_settlement import RazorpaySettlement
from app.models.reconciliation_log import ReconciliationLog
from app.repositories.reconciliation_repo import ReconciliationRepository
from app.repositories.settlement_repo import SettlementRepository
from app.services.razorpay_client import RazorpayClient
from app.services.reconciliation import ReconciliationEngine, verify_batch_audit_chain

NOW = datetime.now(UTC)
OLD = NOW - timedelta(days=30)


def settlement(settlement_id, amount, utr, created=NOW):
    return RazorpaySettlement(
        settlement_id=settlement_id,
        amount=Decimal(amount),
        gross_amount=Decimal(amount),
        fees=Decimal("0.00"),
        tax=Decimal("0.00"),
        utr=utr,
        settlement_created_at=created,
        raw_payload={},
    )


def bank_row(name, amount, utr=None, date=NOW):
    return BankTransaction(
        batch_id="default",
        row_hash=f"keep-{name}",
        date=date,
        description=name,
        utr=utr,
        amount=Decimal(amount),
        direction="CREDIT",
        raw_csv_row={},
    )


async def active_rows() -> dict[str, ReconciliationLog]:
    """Active log of every bank row, keyed by the row's description."""
    async with webhooks.async_session_factory() as db:
        stmt = (
            select(BankTransaction.description, ReconciliationLog)
            .join(ReconciliationLog, ReconciliationLog.bank_tx_id == BankTransaction.id)
            .where(ReconciliationLog.superseded.is_(False))
        )
        rows = (await db.execute(stmt)).all()
    assert len(rows) == len({name for name, _ in rows}), "a bank row has two active logs"
    return dict(rows)


async def log_count() -> int:
    async with webhooks.async_session_factory() as db:
        return len((await db.scalars(select(ReconciliationLog.id))).all())


def snapshot(log):
    return (log.id, log.match_status, log.human_action, log.rzp_settlement_id, log.diagnostic_note)


async def seed_batch() -> None:
    """Reconcile once: suggestions, conflicts, exceptions, a pending row and an exact match."""
    async with webhooks.async_session_factory() as db:
        db.add_all(
            [
                # No UTR on the bank side, so amount + date only suggests these.
                settlement("setl_approve", "1100.00", "UTRSUGGEST0001"),
                settlement("setl_deny", "1200.00", "UTRSUGGEST0002"),
                settlement("setl_untouched", "1300.00", "UTRSUGGEST0003"),
                # Two bank rows on one UTR give a conflict.
                settlement("setl_resolve", "2100.00", "UTRCONFLICT001"),
                settlement("setl_dismiss", "2200.00", "UTRCONFLICT002"),
                settlement("setl_open", "2300.00", "UTRCONFLICT003"),
                settlement("setl_exact", "3100.00", "UTREXACT000001"),
                # Same UTR, wrong amount: exception with a settlement attached.
                settlement("setl_short", "4000.00", "UTRSHORT000001"),
            ]
        )
        rows = [
            bank_row("approve", "1100.00"),
            bank_row("deny", "1200.00"),
            bank_row("untouched", "1300.00"),
            *(bank_row(f"resolve-{n}", "2100.00", "UTRCONFLICT001") for n in "ab"),
            *(bank_row(f"dismiss-{n}", "2200.00", "UTRCONFLICT002") for n in "ab"),
            *(bank_row(f"open-{n}", "2300.00", "UTRCONFLICT003") for n in "ab"),
            bank_row("exact", "3100.00", "UTREXACT000001"),
            bank_row("short", "3500.00", "UTRSHORT000001"),
            # Larger than any sum of the payouts above, so no batched-settlement match.
            bank_row("pending", "99000.00", "UTRPENDING0001"),
            bank_row("late", "6100.00", "UTRLATE0000001", date=OLD),
            bank_row("orphan", "7100.00", "UTRORPHAN00001", date=OLD),
        ]
        db.add_all(rows)
        await db.flush()
        settlements = await SettlementRepository(db).get_all()
        await ReconciliationEngine(ReconciliationRepository(db)).reconcile_batch(rows, settlements)
        await db.commit()


async def act_as_ca(client) -> None:
    rows = await active_rows()
    base = "/api/v1/reconciliation/records"
    calls = [
        (f"{base}/{rows['approve'].id}/approve", {}),
        (f"{base}/{rows['deny'].id}/deny", {"note": "wrong payout"}),
        (f"{base}/{rows['resolve-a'].id}/resolve-conflict", {"chosen_settlement_id": "setl_resolve"}),
        (f"{base}/{rows['dismiss-a'].id}/resolve-conflict", {"chosen_settlement_id": "DISMISS"}),
    ]
    for url, body in calls:
        response = await client.post(url, json=body)
        assert response.status_code == 200, response.text


# Settlements that reach ReconGrid after the CA's review: one for the pending row, one for the old exception.
LATE_SETTLEMENTS = [("setl_pending", 9900000, "UTRPENDING0001"), ("setl_late", 610000, "UTRLATE0000001")]


def api_item(settlement_id, paise, utr):
    return {"id": settlement_id, "amount": paise, "fees": 0, "tax": 0, "utr": utr, "created_at": int(NOW.timestamp())}


async def deliver_by_sync(client, monkeypatch) -> None:
    monkeypatch.setattr(settings, "RAZORPAY_KEY_ID", "rzp_test_unit")
    page = {"items": [api_item(*late) for late in LATE_SETTLEMENTS]}
    monkeypatch.setattr(RazorpayClient, "_fetch_settlements_page", AsyncMock(return_value=page))
    monkeypatch.setattr(RazorpayClient, "sync_refunds", AsyncMock(return_value=0))
    response = await client.post("/api/v1/razorpay/sync", json={"count": 100})
    assert response.status_code == 200, response.text
    assert response.json()["data"]["reconciliation_triggered"] is True


def signed(event_id, event_type, payload):
    body = json.dumps({"id": event_id, "event": event_type, "payload": payload}).encode()
    signature = hmac.new(settings.RAZORPAY_WEBHOOK_SECRET.encode(), body, hashlib.sha256).hexdigest()
    return {"content": body, "headers": {"X-Razorpay-Signature": signature, "Content-Type": "application/json"}}


async def post_webhook(client, event_id, event_type, payload) -> None:
    response = await client.post("/api/v1/webhooks/razorpay", **signed(event_id, event_type, payload))
    assert response.status_code == 200, response.text
    async with webhooks.async_session_factory() as db:
        events = await db.scalars(select(webhooks.ProcessedWebhookEvent))
        assert {e.razorpay_event_id: e.processing_status for e in events}[event_id] == "PROCESSED"


async def deliver_by_webhook(client, monkeypatch) -> None:
    for late in LATE_SETTLEMENTS:
        await post_webhook(
            client, f"evt_{late[0]}", "settlement.processed", {"settlement": {"entity": api_item(*late)}}
        )


@pytest.mark.parametrize("deliver", [deliver_by_sync, deliver_by_webhook], ids=["sync", "webhook"])
async def test_new_settlements_leave_human_decisions_alone(deliver, monkeypatch):
    await seed_batch()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        await act_as_ca(client)
        before = await active_rows()
        assert {name: (log.match_status, log.human_action) for name, log in before.items()} == {
            "approve": ("MATCHED", "APPROVED"),
            "deny": ("EXCEPTION", "DENIED"),
            "untouched": ("SUGGESTED", None),
            "resolve-a": ("MATCHED", "RESOLVED"),
            "resolve-b": ("EXCEPTION", "AUTO_DISPLACED"),
            "dismiss-a": ("EXCEPTION", "DISMISSED"),
            "dismiss-b": ("CONFLICT", None),
            "open-a": ("CONFLICT", None),
            "open-b": ("CONFLICT", None),
            "exact": ("MATCHED", None),
            "short": ("EXCEPTION", None),
            "pending": ("PENDING_SETTLEMENT_DATA", None),
            "late": ("EXCEPTION", None),
            "orphan": ("EXCEPTION", None),
        }
        count_before = await log_count()

        await deliver(client, monkeypatch)

        after = await active_rows()
        resolved = {"pending", "late"}
        for name in set(before) - resolved:
            assert snapshot(after[name]) == snapshot(before[name]), name
        assert {name: (after[name].match_status, after[name].diagnostic_type) for name in resolved} == {
            "pending": ("MATCHED", "EXACT_MATCH"),
            "late": ("MATCHED", "EXACT_MATCH"),
        }
        # Only the two rows that changed got a new log.
        assert await log_count() == count_before + 2

        # A repeat run with the same data writes nothing.
        monkeypatch.setattr(settings, "RAZORPAY_KEY_ID", "")
        response = await client.post("/api/v1/razorpay/sync", json={"count": 100})
        assert response.status_code == 200
        assert await log_count() == count_before + 2

    async with webhooks.async_session_factory() as db:
        assert (await verify_batch_audit_chain(ReconciliationRepository(db), "default")).status == "VERIFIED"


async def test_refund_webhook_resolves_an_open_exception_but_not_a_denied_one():
    async with webhooks.async_session_factory() as db:
        db.add_all(
            [
                settlement("setl_refund_open", "4000.00", "UTRREFUND00001"),
                settlement("setl_refund_no", "5500.00", "UTRREFUND00002"),
            ]
        )
        rows = [bank_row("open", "3500.00", "UTRREFUND00001"), bank_row("denied", "5500.00")]  # no UTR: only suggested
        db.add_all(rows)
        await db.flush()
        settlements = await SettlementRepository(db).get_all()
        await ReconciliationEngine(ReconciliationRepository(db)).reconcile_batch(rows, settlements)
        await db.commit()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        before = await active_rows()
        assert (before["open"].match_status, before["denied"].match_status) == ("EXCEPTION", "SUGGESTED")
        response = await client.post(f"/api/v1/reconciliation/records/{before['denied'].id}/deny", json={})
        assert response.status_code == 200
        denied = snapshot((await active_rows())["denied"])

        for number, settlement_id in enumerate(["setl_refund_open", "setl_refund_no"]):
            async with webhooks.async_session_factory() as db:
                repo = SettlementRepository(db)
                # The settlement report has already linked this refund to its payout.
                await repo.upsert_refund(
                    {
                        "refund_id": f"rfnd_keep_{number}",
                        "payment_id": f"pay_keep_{number}",
                        "settlement_id": settlement_id,
                        "amount": Decimal("500.00"),
                        "status": "pending",
                        "processed_at": NOW,
                        "raw_payload": {},
                    }
                )
                await db.commit()
            refund = {
                "id": f"rfnd_keep_{number}",
                "payment_id": f"pay_keep_{number}",
                "amount": 50000,
                "currency": "INR",
                "status": "processed",
                "created_at": int(NOW.timestamp()),
            }
            await post_webhook(client, f"evt_refund_{number}", "refund.processed", {"refund": {"entity": refund}})

    after = await active_rows()
    assert (after["open"].match_status, after["open"].diagnostic_type) == ("MATCHED", "REFUND_ADJUSTED")
    assert snapshot(after["denied"]) == denied


@pytest.mark.parametrize(
    ("first_amount", "first_status", "first_after"),
    [("97640.00", "MATCHED", "MATCHED"), ("90000.00", "PENDING_SETTLEMENT_DATA", "CONFLICT")],
    ids=["matched-claim-kept", "two-new-claims-conflict"],
)
async def test_contested_settlement_on_sync(first_amount, first_status, first_after):
    """A synced row that contests a MATCHED row becomes the conflict; the MATCHED row is not reopened."""
    async with webhooks.async_session_factory() as db:
        repo = SettlementRepository(db)
        engine = ReconciliationEngine(ReconciliationRepository(db))
        first = bank_row("first", first_amount, "UTRCONTEST0001" if first_status == "MATCHED" else "UTRCONTEST0002")
        db.add(first)
        if first_status == "MATCHED":
            db.add(settlement("setl_contest", "97640.00", "UTRCONTEST0001"))
        await db.flush()
        await engine.reconcile_batch([first], await repo.get_all())
        second = bank_row("second", "97640.00", first.utr)
        db.add(second)
        if first_status != "MATCHED":
            db.add(settlement("setl_contest", "97640.00", "UTRCONTEST0002"))
        await db.flush()
        assert (await active_rows_in(db))["first"] == first_status

        await engine.reconcile_batch([first, second], await repo.get_all(), settlement_sync=True)

        assert await active_rows_in(db) == {"first": first_after, "second": "CONFLICT"}


async def active_rows_in(db) -> dict[str, str]:
    stmt = (
        select(BankTransaction.description, ReconciliationLog.match_status)
        .join(ReconciliationLog, ReconciliationLog.bank_tx_id == BankTransaction.id)
        .where(ReconciliationLog.superseded.is_(False))
    )
    return dict((await db.execute(stmt)).all())


async def test_sync_does_not_hand_out_a_payout_used_by_a_batched_match():
    """A batched match logs one payout, but the other payouts it used are taken too."""
    async with webhooks.async_session_factory() as db:
        repo = SettlementRepository(db)
        engine = ReconciliationEngine(ReconciliationRepository(db))
        db.add_all(
            [
                settlement("setl_part_a", "600.00", "UTRPARTA000001", created=OLD),
                settlement("setl_part_b", "400.00", "UTRPARTB000001", created=OLD),
            ]
        )
        rows = [bank_row("batched", "1000.00", date=OLD), bank_row("single", "600.00", date=OLD)]
        db.add_all(rows)
        await db.flush()
        await engine.reconcile_batch(rows, await repo.get_all())
        logs = (await db.scalars(select(ReconciliationLog))).all()
        assert {(log.match_status, log.diagnostic_type) for log in logs} == {
            ("MATCHED", "BATCHED_SETTLEMENT"),
            ("EXCEPTION", "UNRESOLVED"),
        }

        await engine.reconcile_batch(rows, await repo.get_all(), settlement_sync=True)

        assert await active_rows_in(db) == {"batched": "MATCHED", "single": "EXCEPTION"}
        assert len((await db.scalars(select(ReconciliationLog.id))).all()) == 2


async def test_sync_drops_the_link_when_an_exception_loses_its_settlement():
    async with webhooks.async_session_factory() as db:
        repo = SettlementRepository(db)
        engine = ReconciliationEngine(ReconciliationRepository(db))
        db.add(settlement("setl_moved", "4000.00", "UTRMOVED000001", created=OLD))
        row = bank_row("moved", "3500.00", "UTRMOVED000001", date=OLD)
        db.add(row)
        await db.flush()
        first = (await engine.reconcile_batch([row], await repo.get_all()))[0]
        assert (first.match_status, first.rzp_settlement_id is not None) == ("EXCEPTION", True)

        # Razorpay now reports this payout under another UTR, so the row has nothing to point at.
        await repo.upsert_settlement({"settlement_id": "setl_moved", "utr": "UTRMOVED999999"})
        await engine.reconcile_batch([row], await repo.get_all(), settlement_sync=True)

        active = (await db.scalars(select(ReconciliationLog).where(ReconciliationLog.superseded.is_(False)))).all()
        assert [(log.match_status, log.diagnostic_type, log.rzp_settlement_id) for log in active] == [
            ("EXCEPTION", "UNRESOLVED", None)
        ]

        # Nothing changes on the next run.
        await engine.reconcile_batch([row], await repo.get_all(), settlement_sync=True)
        assert len((await db.scalars(select(ReconciliationLog.id))).all()) == 2
