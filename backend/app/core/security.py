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


_HTTP_413_STATUS: int = getattr(status, "HTTP_413_CONTENT_TOO_LARGE", 413)


async def read_bounded_body(request: Request, max_bytes: int) -> bytes:
    """Read a request body without buffering more than max_bytes into memory."""
    content_length = request.headers.get("content-length")
    if content_length is not None:
        try:
            declared_length = int(content_length.strip())
        except ValueError:
            declared_length = -1
        if declared_length > max_bytes:
            logger.warning(
                "webhook_payload_too_large",
                declared_length=declared_length,
                max_bytes=max_bytes,
            )
            raise HTTPException(
                status_code=_HTTP_413_STATUS,
                detail="Webhook payload exceeds maximum allowed size",
            )

    chunks = bytearray()
    async for chunk in request.stream():
        if not chunk:
            continue
        if len(chunks) + len(chunk) > max_bytes:
            logger.warning(
                "webhook_payload_too_large",
                max_bytes=max_bytes,
            )
            raise HTTPException(
                status_code=_HTTP_413_STATUS,
                detail="Webhook payload exceeds maximum allowed size",
            )
        chunks.extend(chunk)
    return bytes(chunks)


async def razorpay_webhook_guard(
    request: Request,
    x_razorpay_signature: str = Header(default="", alias="X-Razorpay-Signature"),
) -> bytes:
    """FastAPI dependency to guard Razorpay webhook endpoints against forged payloads."""
    raw_body = await read_bounded_body(request, settings.WEBHOOK_MAX_BODY_BYTES)
    request.state.webhook_raw_body = raw_body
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
