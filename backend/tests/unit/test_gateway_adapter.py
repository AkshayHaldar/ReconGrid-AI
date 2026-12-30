"""GatewayAdapter interface, its Razorpay implementation and the gateway_name migration."""

import hashlib
import hmac
import json
import os
import sqlite3
import subprocess
import sys
from datetime import UTC, datetime
from decimal import Decimal
from unittest.mock import AsyncMock, patch

import pytest

from app.core.config import settings
from app.models.razorpay_settlement import RazorpaySettlement
from app.services.gateway_adapter import (
    GatewayAdapter,
    NormalizedSettlement,
    WebhookParseError,
    normalize_amount,
)
from app.services.razorpay_client import RazorpayClient

SETTLEMENT_ITEM = {
    "id": "setl_1",
    "amount": 4910000,
    "fees": 76271,
    "tax": 13729,
    "utr": "CMS1",
    "created_at": 1724496000,
    "status": "processed",
}


def sign(body: bytes, secret: str) -> str:
    return hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


def webhook_body(**overrides) -> bytes:
    payload = {
        "id": "evt_1",
        "event": "settlement.processed",
        "payload": {"settlement": {"entity": SETTLEMENT_ITEM}},
        **overrides,
    }
    return json.dumps(payload).encode()


def test_razorpay_client_implements_gateway_adapter():
    client = RazorpayClient(AsyncMock())

    assert isinstance(client, GatewayAdapter)
    assert client.gateway_name == "razorpay"


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (Decimal("10.005"), Decimal("10.01")),
        (Decimal("10.004"), Decimal("10.00")),
        (Decimal("-10.005"), Decimal("-10.01")),
        (7, Decimal("7.00")),
        ("12.345", Decimal("12.35")),
    ],
)
def test_normalize_amount_rounds_half_up_to_two_places(value, expected):
    result = normalize_amount(value)

    assert result == expected
    assert result.as_tuple().exponent == -2


@pytest.mark.parametrize("value", [1.5, True])
def test_normalize_amount_refuses_floats(value):
    with pytest.raises(TypeError):
        normalize_amount(value)


def test_normalized_settlement_quantizes_every_amount():
    record = NormalizedSettlement(
        gateway_name="razorpay",
        settlement_id="setl_x",
        amount=Decimal("1.005"),
        gross_amount=Decimal("2"),
        fees=Decimal("0.125"),
        tax=Decimal("0"),
        utr=None,
        status="processed",
        settlement_created_at=datetime(2026, 1, 1, tzinfo=UTC),
    )

    assert (record.amount, record.gross_amount, record.fees, record.tax) == (
        Decimal("1.01"),
        Decimal("2.00"),
        Decimal("0.13"),
        Decimal("0.00"),
    )


async def test_fetch_settlements_returns_normalized_records_across_pages():
    client = RazorpayClient(AsyncMock())
    full_page = [{**SETTLEMENT_ITEM, "id": f"setl_{i}"} for i in range(100)]
    last = {**SETTLEMENT_ITEM, "id": "setl_100", "amount": 9820000, "fees": 152542, "tax": 27458, "utr": "CMS2"}

    with (
        patch.object(settings, "RAZORPAY_KEY_ID", "rzp_live_testkey"),
        patch.object(
            client,
            "_fetch_settlements_page",
            AsyncMock(side_effect=[{"items": full_page}, {"items": [last]}]),
        ) as page,
    ):
        records = await client.fetch_settlements(count_limit=150)

    assert [r.settlement_id for r in records] == [f"setl_{i}" for i in range(101)]
    first, final = records[0], records[-1]
    assert first.gateway_name == "razorpay"
    assert (first.amount, first.fees, first.tax, first.gross_amount) == (
        Decimal("49100.00"),
        Decimal("762.71"),
        Decimal("137.29"),
        Decimal("50000.00"),
    )
    assert first.utr == "CMS1"
    assert first.settlement_created_at == datetime.fromtimestamp(1724496000, UTC)
    assert first.raw_payload == full_page[0]
    assert (final.amount, final.gross_amount) == (Decimal("98200.00"), Decimal("100000.00"))
    assert [call.kwargs for call in page.await_args_list] == [
        {"count": 100, "skip": 0},
        {"count": 100, "skip": 100},
    ]


async def test_fetch_settlements_stops_at_the_limit_and_skips_placeholder_keys():
    client = RazorpayClient(AsyncMock())

    with patch.object(settings, "RAZORPAY_KEY_ID", "rzp_test_sample"):
        with patch.object(client, "_fetch_settlements_page", AsyncMock()) as page:
            assert await client.fetch_settlements() == []
    page.assert_not_awaited()

    with patch.object(settings, "RAZORPAY_KEY_ID", "rzp_live_testkey"):
        with patch.object(
            client, "_fetch_settlements_page", AsyncMock(return_value={"items": [SETTLEMENT_ITEM] * 2})
        ) as page:
            records = await client.fetch_settlements(count_limit=2)
    assert len(records) == 2
    page.assert_awaited_once()


async def test_sync_settlements_stores_the_gateway_name_and_exact_amounts():
    client = RazorpayClient(AsyncMock())
    client.sync_refunds = AsyncMock(return_value=0)
    stored = RazorpaySettlement(
        id="s1", settlement_id="setl_1", amount=Decimal("49100.00"), settlement_created_at=datetime.now(UTC)
    )
    client.settlement_repo.upsert_settlement = AsyncMock(return_value=(stored, True))
    client.settlement_repo.get_all = AsyncMock(return_value=[stored])
    client.bank_repo.get_all_by_batch = AsyncMock(return_value=[])

    with (
        patch.object(settings, "RAZORPAY_KEY_ID", "rzp_live_testkey"),
        patch.object(settings, "IS_TEST_MODE", False),
        patch.object(client, "_fetch_settlements_page", AsyncMock(side_effect=[{"items": [SETTLEMENT_ITEM]}])),
    ):
        result = await client.sync_settlements(count_limit=1, batch_id="b1")

    assert (result.fetched_count, result.newly_inserted) == (1, 1)
    (record,) = [call.args[0] for call in client.settlement_repo.upsert_settlement.await_args_list]
    assert record == {
        "gateway_name": "razorpay",
        "settlement_id": "setl_1",
        "amount": Decimal("49100.00"),
        "gross_amount": Decimal("50000.00"),
        "fees": Decimal("762.71"),
        "tax": Decimal("137.29"),
        "utr": "CMS1",
        "status": "processed",
        "settlement_created_at": datetime.fromtimestamp(1724496000, UTC),
        "raw_payload": SETTLEMENT_ITEM,
        "is_test_mode": False,
    }
    assert all(isinstance(record[name], Decimal) for name in ("amount", "gross_amount", "fees", "tax"))


def test_verify_webhook_accepts_only_the_exact_signature(monkeypatch):
    monkeypatch.setattr(settings, "RAZORPAY_WEBHOOK_SECRET", "whsec_unit_test")
    client = RazorpayClient(AsyncMock())
    body = webhook_body()

    assert client.verify_webhook(body, sign(body, "whsec_unit_test")) is True
    assert client.verify_webhook(body, sign(body, "another_secret")) is False
    assert client.verify_webhook(body + b" ", sign(body, "whsec_unit_test")) is False
    assert client.verify_webhook(body, "") is False


def test_verify_webhook_refuses_everything_without_a_configured_secret(monkeypatch):
    monkeypatch.setattr(settings, "RAZORPAY_WEBHOOK_SECRET", "")
    body = webhook_body()

    assert RazorpayClient(AsyncMock()).verify_webhook(body, sign(body, "")) is False


def test_parse_webhook_event_normalizes_a_settlement():
    event = RazorpayClient(AsyncMock()).parse_webhook_event(webhook_body())

    assert (event.gateway_name, event.event_id, event.event_type) == ("razorpay", "evt_1", "settlement.processed")
    assert event.settlement is not None
    assert event.settlement.settlement_id == "setl_1"
    assert event.settlement.amount == Decimal("49100.00")
    assert event.settlement.gross_amount == Decimal("50000.00")


def test_parse_webhook_event_without_a_settlement_entity():
    body = json.dumps({"id": "evt_2", "event": "refund.processed", "payload": {"refund": {"entity": {}}}}).encode()

    event = RazorpayClient(AsyncMock()).parse_webhook_event(body)

    assert event.event_type == "refund.processed"
    assert event.settlement is None


def test_parse_webhook_event_ids_are_stable_for_idempotency():
    client = RazorpayClient(AsyncMock())
    no_id = json.dumps({"event": "payment.captured", "payload": {}}).encode()

    first = client.parse_webhook_event(no_id)
    second = client.parse_webhook_event(no_id)

    assert first.event_id == second.event_id == hashlib.sha256(no_id).hexdigest()
    assert client.parse_webhook_event(json.dumps({"event_id": "evt_9", "event": "x"}).encode()).event_id == "evt_9"


def test_parse_webhook_event_derives_a_settlement_id_when_the_entity_has_none():
    entity = {k: v for k, v in SETTLEMENT_ITEM.items() if k != "id"}
    body = webhook_body(payload={"settlement": {"entity": entity}})

    event = RazorpayClient(AsyncMock()).parse_webhook_event(body)

    assert event.settlement is not None
    assert event.settlement.settlement_id == f"setl_{hashlib.sha256(b'evt_1').hexdigest()[:59]}"


@pytest.mark.parametrize(
    "body",
    [
        b"not json",
        b"\xff\xfe",
        b"[]",
        json.dumps({"id": 5, "event": "x"}).encode(),
        json.dumps({"id": "e", "event": 5}).encode(),
        json.dumps({"id": "e", "event": "settlement.processed", "payload": {}}).encode(),
        json.dumps({"id": "e", "event": "settlement.processed", "payload": {"settlement": {"entity": []}}}).encode(),
        json.dumps(
            {"id": "e", "event": "settlement.processed", "payload": {"settlement": {"entity": {"id": "s" * 65}}}}
        ).encode(),
    ],
)
def test_parse_webhook_event_rejects_malformed_bodies(body):
    with pytest.raises(WebhookParseError):
        RazorpayClient(AsyncMock()).parse_webhook_event(body)


def test_alembic_0005_adds_and_drops_gateway_name(tmp_path):
    backend_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
    db_file = tmp_path / "migrate.db"
    env = {**os.environ, "DATABASE_URL": f"sqlite+aiosqlite:///{db_file}"}

    def alembic(*args):
        subprocess.run(
            [sys.executable, "-m", "alembic", *args], cwd=backend_dir, env=env, check=True, capture_output=True
        )

    def columns():
        with sqlite3.connect(db_file) as conn:
            return [row[1] for row in conn.execute("PRAGMA table_info(razorpay_settlements)")]

    alembic("upgrade", "0004_razorpay_adjustments")
    assert "gateway_name" not in columns()
    with sqlite3.connect(db_file) as conn:
        conn.execute(
            "INSERT INTO razorpay_settlements (id, created_at, updated_at, settlement_id, amount, gross_amount, fees, "
            "tax, status, settlement_created_at, raw_payload, is_test_mode) VALUES ('r1', '2026-01-01', '2026-01-01', "
            "'setl_old', 10.00, 10.00, 0, 0, 'processed', '2026-01-01', '{}', 0)"
        )

    alembic("upgrade", "head")
    assert "gateway_name" in columns()
    with sqlite3.connect(db_file) as conn:
        assert conn.execute("SELECT gateway_name FROM razorpay_settlements").fetchall() == [("razorpay",)]

    alembic("downgrade", "0004_razorpay_adjustments")
    assert "gateway_name" not in columns()
    with sqlite3.connect(db_file) as conn:
        assert conn.execute("SELECT settlement_id FROM razorpay_settlements").fetchall() == [("setl_old",)]
