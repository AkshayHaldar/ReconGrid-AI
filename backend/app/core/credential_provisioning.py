"""CSPRNG-backed bearer credential provisioning helpers."""

import hashlib
import secrets


def generate_api_token() -> str:
    """Generate a URL-safe bearer token with 32 bytes of randomness."""
    return secrets.token_urlsafe(32)


def token_digest(token: str) -> str:
    """Return the SHA-256 digest configured by the API credential store."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()

