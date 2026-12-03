"""Authenticated AsyncClient helper for backend API tests."""

import hashlib
import secrets

from httpx import ASGITransport, AsyncClient

TEST_API_TOKENS = {
    "ADMIN": secrets.token_urlsafe(32),
    "CA_REVIEWER": secrets.token_urlsafe(32),
    "READ_ONLY_AUDITOR": secrets.token_urlsafe(32),
}


def test_token_digest(role: str) -> str:
    return hashlib.sha256(TEST_API_TOKENS[role].encode("utf-8")).hexdigest()


def api_headers(role: str = "ADMIN") -> dict[str, str]:
    return {"Authorization": f"Bearer {TEST_API_TOKENS[role]}"}


def authenticated_client(
    transport: ASGITransport,
    base_url: str = "http://test",
    role: str = "ADMIN",
    **kwargs,
) -> AsyncClient:
    """Create a client carrying a configured test-only bearer token."""
    headers = api_headers(role)
    headers.update(kwargs.pop("headers", {}))
    return AsyncClient(transport=transport, base_url=base_url, headers=headers, **kwargs)
