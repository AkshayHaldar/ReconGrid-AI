"""Fee profile endpoints and their effect on reconciliation."""

from datetime import UTC, datetime
from decimal import Decimal

from httpx import ASGITransport, AsyncClient

from app.main import app
from app.models.bank_transaction import BankTransaction
from app.models.razorpay_settlement import RazorpaySettlement
from app.repositories.reconciliation_repo import ReconciliationRepository
from app.services.reconciliation import ReconciliationEngine

URL = "/api/v1/reconciliation/{}/fee-profile"
RULES = {"rules": [{"name": "Negotiated", "mdr_rate": "0.0175"}]}


def client():
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


async def test_default_batch_override_global_fallback_and_removal():
    async with client() as http:
        first = (await http.get(URL.format("fees-a"))).json()["data"]
        assert first["source"] == "default"
        assert Decimal(first["rules"][0]["mdr_rate"]) == Decimal("0.02")

        assert (await http.put(URL.format("__global__"), json=RULES)).status_code == 200
        assert (await http.get(URL.format("fees-a"))).json()["data"]["source"] == "global"

        own = await http.put(URL.format("fees-a"), json={"rules": [{"name": "UPI", "mdr_rate": "0"}]})
        assert own.json()["data"]["source"] == "batch"

        removed = await http.put(URL.format("fees-a"), json={"rules": []})
        assert removed.json()["data"]["source"] == "global"


async def test_invalid_rules_are_rejected():
    bad = [
        {"rules": [{"name": "x", "mdr_rate": 0.02}]},
        {"rules": [{"name": "x", "mdr_rate": "0.5"}]},
        {"rules": [{"name": "x", "mdr_rate": "-0.01"}]},
        {"rules": [{"name": "x", "mdr_rate": "0.02", "flat_fee": "1.005"}]},
        {"rules": [{"name": "<b>", "mdr_rate": "0.02"}]},
    ]
    async with client() as http:
        for body in bad:
            assert (await http.put(URL.format("fees-b"), json=body)).status_code == 422, body


async def test_engine_uses_the_saved_profile(db_session):
    async with client() as http:
        await http.put(URL.format("fees-c"), json=RULES)
    bank = BankTransaction(
        batch_id="fees-c",
        row_hash="fees-c-1",
        date=datetime(2026, 1, 2, tzinfo=UTC),
        amount=Decimal("97935.00"),
        direction="CREDIT",
        description="CMS",
        utr="UTRFEES01",
    )
    settlement = RazorpaySettlement(
        settlement_id="setl_fees",
        amount=Decimal("97000.00"),
        gross_amount=Decimal("100000.00"),
        utr="UTRFEES01",
        settlement_created_at=datetime(2026, 1, 1, tzinfo=UTC),
        raw_payload={},
    )
    db_session.add_all([bank, settlement])
    await db_session.flush()
    engine = ReconciliationEngine(ReconciliationRepository(db_session))
    logs = await engine.reconcile_batch([bank], [settlement], batch_id="fees-c")
    assert logs[0].match_status == "MATCHED"
    assert "Negotiated" in logs[0].diagnostic_note


async def test_tally_export_books_the_saved_profile_fee(db_session):
    async with client() as http:
        await http.put(URL.format("fees-d"), json=RULES)
        bank = BankTransaction(
            batch_id="fees-d",
            row_hash="fees-d-1",
            date=datetime(2026, 1, 2, tzinfo=UTC),
            amount=Decimal("97935.00"),
            direction="CREDIT",
            description="CMS",
            utr="UTRFEES02",
        )
        settlement = RazorpaySettlement(
            settlement_id="setl_fees_d",
            amount=Decimal("97000.00"),
            gross_amount=Decimal("100000.00"),
            utr="UTRFEES02",
            settlement_created_at=datetime(2026, 1, 1, tzinfo=UTC),
            raw_payload={},
        )
        db_session.add_all([bank, settlement])
        await db_session.flush()
        engine = ReconciliationEngine(ReconciliationRepository(db_session))
        await engine.reconcile_batch([bank], [settlement], batch_id="fees-d")
        await db_session.commit()
        response = await http.get("/api/v1/reconciliation/fees-d/export-tally-xml")
    assert response.status_code == 200
    assert response.headers["x-skipped-vouchers"] == "0"
    assert "1750.00" in response.text and "315.00" in response.text
