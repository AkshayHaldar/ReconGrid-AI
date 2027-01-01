"""Cryptographic security and webhook signature verification."""

import base64
import binascii
import hashlib
import hmac
import ipaddress
import os

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from fastapi import Header, HTTPException, Request, status

from app.core.config import settings
from app.core.logging import logger
from app.core.rate_limit import rate_limiter
from app.core.secret_format import ENCRYPTED_PREFIX, NONCE_BYTES, sealed_blob


def _master_key() -> bytes:
    """Returns the 32-byte AES-256 key from ENCRYPTION_MASTER_KEY (urlsafe base64)."""
    raw = settings.ENCRYPTION_MASTER_KEY
    if not raw:
        raise ValueError("ENCRYPTION_MASTER_KEY is not set")
    try:
        key = base64.urlsafe_b64decode(raw.encode("ascii"))
    except (binascii.Error, UnicodeEncodeError) as exc:
        raise ValueError("ENCRYPTION_MASTER_KEY must be urlsafe base64") from exc
    if len(key) != 32:
        raise ValueError("ENCRYPTION_MASTER_KEY must decode to 32 bytes (AES-256)")
    return key


def encrypt_secret(plaintext: str) -> str:
    """Encrypts a secret with AES-256-GCM. Output is `enc:` + urlsafe base64(nonce + ciphertext)."""
    nonce = os.urandom(NONCE_BYTES)
    sealed = AESGCM(_master_key()).encrypt(nonce, plaintext.encode("utf-8"), None)
    return ENCRYPTED_PREFIX + base64.urlsafe_b64encode(nonce + sealed).decode("ascii")


def decrypt_secret(ciphertext: str) -> str:
    """Reverses encrypt_secret. Raises ValueError for malformed input or a wrong key."""
    token = ciphertext[len(ENCRYPTED_PREFIX) :] if ciphertext.startswith(ENCRYPTED_PREFIX) else ciphertext
    try:
        blob = base64.urlsafe_b64decode(token.encode("ascii"))
        return AESGCM(_master_key()).decrypt(blob[:NONCE_BYTES], blob[NONCE_BYTES:], None).decode("utf-8")
    except (binascii.Error, UnicodeError, InvalidTag) as exc:
        raise ValueError("Unable to decrypt secret") from exc


def resolve_secret(value: str) -> str:
    """Returns the plaintext for a configured secret, decrypting it only if it is stored as `enc:...`.

    A value that starts with `enc:` but is too short to hold a nonce and GCM tag cannot be
    ciphertext, so it is returned as the plaintext it must be.
    """
    if sealed_blob(value) is not None:
        return decrypt_secret(value)
    return value


def mask_secret(value: str, visible_prefix: int = 8, visible_suffix: int = 4) -> str:
    """Masks a credential for logs and API responses, keeping only a short prefix and suffix."""
    if not value:
        return ""
    if len(value) <= visible_prefix + visible_suffix:
        return "•" * len(value)
    hidden = len(value) - visible_prefix - visible_suffix
    # value[-0:] is the whole string, so a zero-length suffix must be handled explicitly.
    tail = value[-visible_suffix:] if visible_suffix > 0 else ""
    return value[:visible_prefix] + "•" * hidden + tail


def is_internal_ip(client_ip: str | None) -> bool:
    """Checks whether an IP address belongs to loopback or RFC1918 private subnets."""
    if not client_ip:
        return False
    if client_ip in ("localhost", "testclient", "127.0.0.1", "::1"):
        return True
    try:
        ip = ipaddress.ip_address(client_ip)
        return ip.is_loopback or ip.is_private
    except ValueError:
        return False


def verify_razorpay_signature(raw_body: bytes, signature: str, secret: str) -> bool:
    """Verifies Razorpay HMAC SHA-256 signature using constant-time comparison."""
    if not signature or not secret:
        return False
    expected = hmac.new(
        key=secret.encode("utf-8"),
        msg=raw_body,
        digestmod=hashlib.sha256,
    ).hexdigest()
    return hmac.compare_digest(expected, signature)


async def razorpay_webhook_guard(
    request: Request,
    x_razorpay_signature: str = Header(default="", alias="X-Razorpay-Signature"),
) -> bytes:
    """FastAPI dependency to guard Razorpay webhook endpoints against forged payloads."""
    raw_body = await request.body()
    if not x_razorpay_signature or not verify_razorpay_signature(
        raw_body, x_razorpay_signature, resolve_secret(settings.RAZORPAY_WEBHOOK_SECRET)
    ):
        logger.warning(
            "webhook_signature_verification_failed",
            received_signature_len=len(x_razorpay_signature),
        )
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid webhook signature",
        )
    return raw_body


async def metrics_access_guard(
    request: Request,
    authorization: str | None = Header(default=None),
) -> None:
    """Protects the /metrics endpoint with optional internal bearer token or internal network check."""
    expected_token: str | None
    try:
        expected_token = resolve_secret(settings.METRICS_BEARER_TOKEN or "").strip()
    except ValueError as exc:
        logger.warning("metrics_bearer_token_decrypt_failed", error=str(exc))
        expected_token = None

    if expected_token == "":
        return

    # 1. Bearer Token Check (fail closed when token decryption failed)
    if expected_token is not None and authorization:
        parts = authorization.split()
        if len(parts) == 2 and parts[0].lower() == "bearer":
            if hmac.compare_digest(parts[1], expected_token):
                return

    # 2. Internal Network Check (Client IP or X-Forwarded-For)
    client_ip = None
    if request.client:
        client_ip = request.client.host
    if not client_ip and "x-forwarded-for" in request.headers:
        client_ip = request.headers["x-forwarded-for"].split(",")[0].strip()

    if client_ip and (client_ip in settings.METRICS_INTERNAL_IPS or is_internal_ip(client_ip)):
        return

    logger.warning("metrics_unauthorized_access_attempt", client_ip=client_ip)
    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Unauthorized metrics access. Valid Bearer token or internal network required.",
        headers={"WWW-Authenticate": "Bearer"},
    )


def client_ip_for_rate_limit(request: Request) -> str:
    """Client address used as the rate-limit key; X-Forwarded-For is honoured only when explicitly trusted."""
    if settings.RATE_LIMIT_TRUST_PROXY_HEADERS:
        forwarded = request.headers.get("x-forwarded-for", "").split(",")[0].strip()
        if forwarded:
            return forwarded
    return request.client.host if request.client else "unknown"


def rate_limit_guard(scope: str, limit_setting: str):
    """Builds a FastAPI dependency allowing `settings.<limit_setting>` requests per window per client IP.

    Over the limit it raises 429 with a Retry-After header and the standard RATE_LIMITED error envelope.
    """

    async def guard(request: Request) -> None:
        limit: int = getattr(settings, limit_setting)
        if not settings.RATE_LIMIT_ENABLED or limit <= 0:
            return
        client_ip = client_ip_for_rate_limit(request)
        decision = await rate_limiter.hit(f"{scope}:{client_ip}", limit, settings.RATE_LIMIT_WINDOW_SECONDS)
        if decision.allowed:
            return
        logger.warning("rate_limit_exceeded", scope=scope, client_ip=client_ip, retry_after=decision.retry_after)
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail={
                "code": "RATE_LIMITED",
                "message": f"Too many requests. Try again in {decision.retry_after} seconds.",
                "details": {"retry_after_seconds": decision.retry_after, "limit": limit},
            },
            headers={"Retry-After": str(decision.retry_after)},
        )

    return guard


qa_ask_rate_limit = rate_limit_guard("qa_ask", "RATE_LIMIT_QA_ASK")
bank_upload_rate_limit = rate_limit_guard("bank_upload", "RATE_LIMIT_BANK_UPLOAD")
razorpay_webhook_rate_limit = rate_limit_guard("webhook_razorpay", "RATE_LIMIT_WEBHOOK_RAZORPAY")
