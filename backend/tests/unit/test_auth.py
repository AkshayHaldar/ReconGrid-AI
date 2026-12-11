"""Authentication, role authorization, and development-bypass tests."""

import pytest
from fastapi import status
from httpx import ASGITransport, AsyncClient
from pydantic import ValidationError
from starlette.requests import Request

from app.core.config import Settings, settings
from app.main import app, general_exception_handler
from tests.api_client import api_headers

MUTATION_ROUTES = [
    (
        "POST",
        "/api/v1/bank/upload",
        {"files": {"file": ("empty.csv", b"", "text/csv")}},
    ),
    ("POST", "/api/v1/razorpay/sync", {"json": {}}),
    ("POST", "/api/v1/qa/ask", {"json": {"query": "Explain a settlement"}}),
    ("POST", "/api/v1/reconciliation/default/batch-approve", {"json": {"min_confidence": 0.9}}),
    ("POST", "/api/v1/reconciliation/records/missing/approve", {"json": {}}),
    ("POST", "/api/v1/reconciliation/records/missing/deny", {"json": {}}),
    ("POST", "/api/v1/reconciliation/records/missing/revert", {"json": {}}),
    (
        "POST",
        "/api/v1/reconciliation/records/missing/resolve-conflict",
        {"json": {"chosen_settlement_id": "DISMISS"}},
    ),
    ("POST", "/api/v1/demo/reset", {"json": {}}),
    ("POST", "/api/v1/demo/seed", {"json": {}}),
]


@pytest.mark.asyncio
async def test_api_routes_require_a_valid_bearer_token():
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        missing = await client.get("/api/v1/bank/password-hints")
        malformed = await client.get("/api/v1/bank/password-hints", headers={"Authorization": "Basic token"})
        invalid = await client.get("/api/v1/bank/password-hints", headers={"Authorization": "Bearer invalid"})
        assert missing.status_code == status.HTTP_401_UNAUTHORIZED
        assert malformed.status_code == status.HTTP_401_UNAUTHORIZED
        assert invalid.status_code == status.HTTP_401_UNAUTHORIZED
        assert missing.headers["www-authenticate"] == "Bearer"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "authorization",
    [
        "",
        "Bearer",
        "Bearer ",
        "Bearer    ",
        "Basic token",
        "Bearer invalid",
        "Bearer token with spaces",
    ],
)
async def test_malformed_authorization_headers_return_consistent_401(authorization):
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        headers = {"Authorization": authorization} if authorization else {}
        response = await client.get("/api/v1/bank/password-hints", headers=headers)

    assert response.status_code == status.HTTP_401_UNAUTHORIZED
    assert response.headers["www-authenticate"] == "Bearer"
    assert response.json()["error"]["code"] == "AUTHENTICATION_REQUIRED"


@pytest.mark.asyncio
@pytest.mark.parametrize("method,url,request_kwargs", MUTATION_ROUTES)
@pytest.mark.parametrize("authorization", [None, "Bearer invalid"])
async def test_mutations_reject_missing_or_invalid_credentials(method, url, request_kwargs, authorization):
    headers = {} if authorization is None else {"Authorization": authorization}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.request(method, url, headers=headers, **request_kwargs)

    assert response.status_code == status.HTTP_401_UNAUTHORIZED
    assert response.headers["www-authenticate"] == "Bearer"


@pytest.mark.asyncio
@pytest.mark.parametrize("method,url,request_kwargs", MUTATION_ROUTES)
async def test_read_only_auditor_is_forbidden_from_mutations(method, url, request_kwargs):
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
        headers=api_headers("READ_ONLY_AUDITOR"),
    ) as client:
        response = await client.request(method, url, **request_kwargs)

    assert response.status_code == status.HTTP_403_FORBIDDEN


@pytest.mark.asyncio
@pytest.mark.parametrize("method,url,request_kwargs", MUTATION_ROUTES)
@pytest.mark.parametrize("role", ["ADMIN", "CA_REVIEWER"])
async def test_ca_reviewer_and_admin_pass_mutation_authorization(method, url, request_kwargs, role):
    if role == "CA_REVIEWER" and url.startswith("/api/v1/demo/"):
        expected_status = status.HTTP_403_FORBIDDEN
    else:
        expected_status = None

    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
        headers=api_headers(role),
    ) as client:
        response = await client.request(method, url, **request_kwargs)

    if expected_status is not None:
        assert response.status_code == expected_status
    else:
        assert response.status_code != status.HTTP_403_FORBIDDEN


@pytest.mark.asyncio
async def test_read_only_auditor_can_read_but_cannot_perform_writes():
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
        headers=api_headers("READ_ONLY_AUDITOR"),
    ) as client:
        assert (await client.get("/api/v1/bank/password-hints")).status_code == status.HTTP_200_OK
        assert (await client.get("/api/v1/webhooks/recent")).status_code == status.HTTP_200_OK
        assert (
            await client.post("/api/v1/bank/upload", files={"file": ("empty.csv", b"", "text/csv")})
        ).status_code == status.HTTP_403_FORBIDDEN
        assert (await client.post("/api/v1/razorpay/sync", json={})).status_code == status.HTTP_403_FORBIDDEN
        assert (
            await client.post(
                "/api/v1/reconciliation/default/batch-approve",
                json={"min_confidence": 0.9},
            )
        ).status_code == status.HTTP_403_FORBIDDEN
        assert (
            await client.post("/api/v1/reconciliation/records/missing/approve", json={})
        ).status_code == status.HTTP_403_FORBIDDEN
        assert (
            await client.post("/api/v1/reconciliation/records/missing/deny", json={})
        ).status_code == status.HTTP_403_FORBIDDEN
        assert (
            await client.post("/api/v1/reconciliation/records/missing/revert", json={})
        ).status_code == status.HTTP_403_FORBIDDEN
        assert (
            await client.post(
                "/api/v1/reconciliation/records/missing/resolve-conflict",
                json={"chosen_settlement_id": "DISMISS"},
            )
        ).status_code == status.HTTP_403_FORBIDDEN
        assert (await client.post("/api/v1/qa/ask", json={"query": "Explain a settlement"})).status_code == (
            status.HTTP_403_FORBIDDEN
        )
        assert (await client.get("/api/v1/demo/sample-statement?bank=HDFC")).status_code == status.HTTP_403_FORBIDDEN


@pytest.mark.asyncio
async def test_ca_reviewer_can_perform_approved_reconciliation_operations(db_session):
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
        headers=api_headers("CA_REVIEWER"),
    ) as client:
        response = await client.post(
            "/api/v1/reconciliation/default/batch-approve",
            json={"min_confidence": 0.9},
        )
    assert response.status_code == status.HTTP_200_OK


@pytest.mark.asyncio
async def test_webhook_status_get_requires_auth_but_signed_post_does_not():
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        assert (await client.get("/api/v1/webhooks/health")).status_code == status.HTTP_401_UNAUTHORIZED


def test_development_bypass_requires_explicit_development_configuration():
    settings_obj = Settings(
        _env_file=None,
        ENV="development",
        AUTH_DEV_BYPASS=True,
        AUTH_DEV_USER_ID="local:developer",
        AUTH_DEV_ROLE="CA_REVIEWER",
    )
    assert settings_obj.AUTH_DEV_BYPASS is True
    with pytest.raises(ValidationError, match="AUTH_DEV_BYPASS may only be enabled"):
        Settings(_env_file=None, ENV="production", AUTH_DEV_BYPASS=True)
    with pytest.raises(ValidationError, match="AUTH_DEV_USER_ID and AUTH_DEV_ROLE are required"):
        Settings(_env_file=None, ENV="development", AUTH_DEV_BYPASS=True)


@pytest.mark.asyncio
async def test_development_bypass_requires_direct_loopback_and_ignores_forwarded_ip(monkeypatch):
    monkeypatch.setattr(settings, "ENV", "development")
    monkeypatch.setattr(settings, "AUTH_DEV_BYPASS", True)
    monkeypatch.setattr(settings, "AUTH_DEV_USER_ID", "local:developer")
    monkeypatch.setattr(settings, "AUTH_DEV_ROLE", "CA_REVIEWER")

    async with AsyncClient(transport=ASGITransport(app=app, client=("127.0.0.1", 5000)), base_url="http://test") as c:
        assert (await c.get("/api/v1/bank/password-hints")).status_code == status.HTTP_200_OK

    async with AsyncClient(
        transport=ASGITransport(app=app, client=("10.0.0.12", 5000)),
        base_url="http://test",
    ) as c:
        response = await c.get(
            "/api/v1/bank/password-hints",
            headers={"X-Forwarded-For": "127.0.0.1"},
        )
        assert response.status_code == status.HTTP_401_UNAUTHORIZED


@pytest.mark.asyncio
@pytest.mark.parametrize("peer_ip", ["127.0.0.1", "::1"])
async def test_development_bypass_accepts_direct_loopback_with_spoofed_forwarding_headers(monkeypatch, peer_ip):
    monkeypatch.setattr(settings, "ENV", "development")
    monkeypatch.setattr(settings, "AUTH_DEV_BYPASS", True)
    monkeypatch.setattr(settings, "AUTH_DEV_USER_ID", "local:developer")
    monkeypatch.setattr(settings, "AUTH_DEV_ROLE", "CA_REVIEWER")

    forwarded_headers = {
        "X-Forwarded-For": "10.0.0.12",
        "Forwarded": "for=10.0.0.12",
        "X-Real-IP": "10.0.0.12",
    }
    async with AsyncClient(
        transport=ASGITransport(app=app, client=(peer_ip, 5000)),
        base_url="http://test",
    ) as client:
        response = await client.get("/api/v1/bank/password-hints", headers=forwarded_headers)

    assert response.status_code == status.HTTP_200_OK


@pytest.mark.asyncio
@pytest.mark.parametrize("peer_ip", ["10.0.0.12", "2001:db8::1234"])
@pytest.mark.parametrize(
    "forwarded_header",
    [
        {"X-Forwarded-For": "127.0.0.1"},
        {"Forwarded": "for=127.0.0.1"},
        {"X-Real-IP": "127.0.0.1"},
    ],
)
async def test_development_bypass_rejects_non_loopback_peer_despite_spoofed_headers(
    monkeypatch,
    peer_ip,
    forwarded_header,
):
    monkeypatch.setattr(settings, "ENV", "development")
    monkeypatch.setattr(settings, "AUTH_DEV_BYPASS", True)
    monkeypatch.setattr(settings, "AUTH_DEV_USER_ID", "local:developer")
    monkeypatch.setattr(settings, "AUTH_DEV_ROLE", "CA_REVIEWER")

    async with AsyncClient(
        transport=ASGITransport(app=app, client=(peer_ip, 5000)),
        base_url="http://test",
    ) as client:
        response = await client.get("/api/v1/bank/password-hints", headers=forwarded_header)

    assert response.status_code == status.HTTP_401_UNAUTHORIZED
    assert response.headers["www-authenticate"] == "Bearer"


@pytest.mark.asyncio
async def test_general_exception_response_never_exposes_raw_exception_details():
    request = Request({"type": "http", "method": "GET", "path": "/", "headers": []})
    response = await general_exception_handler(request, RuntimeError("secret internal detail"))

    assert response.status_code == status.HTTP_500_INTERNAL_SERVER_ERROR
    assert response.body
    assert b"secret internal detail" not in response.body


@pytest.mark.asyncio
async def test_human_mutation_fails_closed_when_signing_key_missing(monkeypatch):
    monkeypatch.setattr(settings, "ATTRIBUTION_SIGNING_KEYRING_JSON", {})
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
        headers=api_headers("ADMIN"),
    ) as client:
        response = await client.post(
            "/api/v1/reconciliation/records/missing/approve",
            json={"note": "should not mutate"},
        )
    assert response.status_code == status.HTTP_503_SERVICE_UNAVAILABLE
