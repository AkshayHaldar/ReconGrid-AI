"""CORS, origin check and API docs exposure on the real application (issue #211)."""

import hashlib
import hmac
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient

from app.core.config import settings
from app.main import app

ALLOWED = "http://localhost:3000"
EVIL = "https://evil.example"
WRITE = "/api/v1/reconciliation/records/1/approve"
BACKEND_DIR = Path(__file__).resolve().parents[2]


@pytest.fixture
async def client():
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as http:
        yield http


def is_rejected(response) -> bool:
    return response.status_code == 403 and response.json()["error"]["code"] == "ORIGIN_NOT_ALLOWED"


@pytest.mark.parametrize(
    "headers",
    [
        {"Origin": EVIL},
        {"Origin": "null"},
        {"Origin": ""},
        {"Origin": "http://localhost:3000.evil.example"},
        {"Origin": "https://localhost:3000"},
        {"Origin": "http://localhost:9999"},
        {"Origin": EVIL, "Referer": f"{ALLOWED}/"},
        {"Referer": f"{EVIL}/page"},
        {"Referer": f"{EVIL}/?next={ALLOWED}"},
        {"Referer": "http://["},
        {"Sec-Fetch-Site": "cross-site"},
        {"Cookie": "session=abc"},
    ],
)
async def test_untrusted_browser_writes_are_rejected(client, headers):
    assert is_rejected(await client.post(WRITE, headers=headers))


@pytest.mark.parametrize(
    "headers",
    [
        {"Origin": ALLOWED},
        {"Origin": ALLOWED, "Cookie": "session=abc", "Sec-Fetch-Site": "same-origin"},
        {"Referer": f"{ALLOWED}/batches?id=1"},
        {},  # curl and server-to-server clients
    ],
)
async def test_trusted_writes_reach_the_route(client, headers):
    response = await client.post("/api/v1/demo/reset", headers=headers)
    assert response.status_code == 200


async def test_every_write_route_except_the_webhook_is_protected(client):
    checked = 0
    for path, operations in app.openapi()["paths"].items():
        for method in operations.keys() - {"get", "head", "options"}:
            response = await client.request(method, path.replace("{", "").replace("}", ""), headers={"Origin": EVIL})
            assert is_rejected(response) is (path != "/api/v1/webhooks/razorpay"), f"{method} {path}"
            checked += 1
    assert checked > 5


async def test_reads_are_not_blocked(client):
    assert (await client.get("/health", headers={"Origin": EVIL})).status_code == 200


async def test_signed_webhook_is_accepted_whatever_its_headers(client):
    body = json.dumps({"event": "payment.captured", "payload": {}}).encode()
    signature = hmac.new(settings.RAZORPAY_WEBHOOK_SECRET.encode(), body, hashlib.sha256).hexdigest()
    for extra in ({}, {"Origin": EVIL, "Cookie": "a=b"}):
        response = await client.post(
            "/api/v1/webhooks/razorpay",
            content=body,
            headers={"X-Razorpay-Signature": signature, "Content-Type": "application/json", **extra},
        )
        assert response.status_code == 200, response.text


async def test_unsigned_webhook_is_still_rejected(client):
    response = await client.post("/api/v1/webhooks/razorpay", content=b"{}", headers={"X-Razorpay-Signature": "bad"})
    assert response.status_code == 400


async def preflight(client, method="POST", headers="content-type", origin=ALLOWED):
    return await client.options(
        WRITE,
        headers={"Origin": origin, "Access-Control-Request-Method": method, "Access-Control-Request-Headers": headers},
    )


async def test_cors_lists_methods_and_headers_explicitly(client):
    response = await preflight(client)
    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == ALLOWED
    assert response.headers["access-control-allow-methods"] == "GET, POST"
    allowed_headers = response.headers["access-control-allow-headers"].lower()
    assert "content-type" in allowed_headers
    assert "*" not in allowed_headers


async def test_cors_refuses_other_methods_headers_and_origins(client):
    assert (await preflight(client, method="DELETE")).status_code == 400
    assert (await preflight(client, headers="x-custom")).status_code == 400
    refused = await preflight(client, origin=EVIL)
    assert refused.status_code == 400
    assert "access-control-allow-origin" not in refused.headers


async def test_docs_are_available_outside_production(client):
    for path in ("/docs", "/redoc", "/openapi.json"):
        assert (await client.get(path)).status_code == 200


PRODUCTION_ENV = {
    "ENV": "production",
    "IS_TEST_MODE": "false",
    "ENABLE_DEMO": "false",
    "DATABASE_URL": "postgresql+asyncpg://user:pass@127.0.0.1/unused",
    "RAZORPAY_KEY_ID": "rzp_live_realprod123",
    "RAZORPAY_KEY_SECRET": "sec_realprod123",
    "RAZORPAY_WEBHOOK_SECRET": "whsec_realprod123",
}

# The docs routes are fixed when app.main is imported, so production needs its own process.
PRODUCTION_PROBE = """
import asyncio
from httpx import ASGITransport, AsyncClient
from app.main import app

async def main():
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        for path in ("/docs", "/redoc", "/openapi.json", "/docs/oauth2-redirect", "/health"):
            print(path, (await client.get(path)).status_code)

asyncio.run(main())
"""


def run_in_production(cors_origins: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-c", PRODUCTION_PROBE],
        cwd=BACKEND_DIR,
        env={**os.environ, **PRODUCTION_ENV, "CORS_ORIGINS": cors_origins},
        capture_output=True,
        text=True,
        timeout=60,
    )


def test_docs_are_disabled_in_production():
    result = run_in_production('["https://app.example.com"]')
    assert result.returncode == 0, result.stderr
    statuses = dict(line.split() for line in result.stdout.splitlines() if line.startswith("/"))
    assert statuses == {
        "/docs": "404",
        "/redoc": "404",
        "/openapi.json": "404",
        "/docs/oauth2-redirect": "404",
        "/health": "200",
    }


def test_production_app_does_not_start_with_localhost_cors():
    result = run_in_production('["http://localhost:3000"]')
    assert result.returncode != 0
    assert "must not contain a localhost origin" in result.stderr
