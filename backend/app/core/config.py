"""Application configuration using Pydantic Settings."""

import base64
import binascii
import ipaddress
import re
from decimal import Decimal
from typing import Literal
from urllib.parse import urlsplit

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.core.secret_format import sealed_blob


def _is_local_host(host: str) -> bool:
    host = host.rstrip(".")
    if host == "localhost" or host.endswith(".localhost"):
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    return ip.is_loopback or ip.is_unspecified


def _check_production_origin(origin: str) -> None:
    """Raises ValueError unless origin is a public browser origin such as https://app.example.com."""
    if "*" in origin:
        raise ValueError("CORS_ORIGINS must not contain a wildcard in production environments.")
    # Rebuild the origin as a browser sends it: no path, no user name, no default port. Anything else never matches.
    try:
        parts = urlsplit(origin)
        scheme, host, port = parts.scheme, parts.hostname or "", parts.port
        # Browsers read a host ending in a number as IPv4 and send it in full: 127.1 becomes 127.0.0.1.
        if re.search(r"(^|\.)([0-9]+|0x[0-9a-f]*)\.?$", host):
            ipaddress.IPv4Address(host)
    except ValueError:  # bad port, unclosed IPv6 bracket or shortened IPv4 address
        scheme, host, port = "", "", None
    browser_form = f"{scheme}://[{host}]" if ":" in host else f"{scheme}://{host}"
    if port is not None and port != {"http": 80, "https": 443}.get(scheme):
        browser_form += f":{port}"
    if not host or scheme not in ("http", "https") or origin != browser_form:
        raise ValueError(f"CORS_ORIGINS entry {origin!r} must look like https://app.example.com or https://host:8443.")
    if _is_local_host(host):
        raise ValueError(f"CORS_ORIGINS must not contain a localhost origin ({origin}) in production environments.")


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # Razorpay Test / Live Configuration (No hardcoded sample secrets)
    RAZORPAY_KEY_ID: str = ""
    RAZORPAY_KEY_SECRET: str = ""
    RAZORPAY_WEBHOOK_SECRET: str = ""
    # Urlsafe base64 of 32 random bytes. Secrets stored as "enc:..." are decrypted with it at use time.
    ENCRYPTION_MASTER_KEY: str = ""
    # HMAC key used to sign Audit Compliance Certificates. Empty means certificates carry a content hash only.
    AUDIT_SIGNING_KEY: str = ""

    # Database: Defaults to SQLite for zero-friction local run/tests, easily points to PostgreSQL
    DATABASE_URL: str = "sqlite+aiosqlite:///./recongrid.db"

    # Job Queue / Cache
    REDIS_URL: str = "redis://localhost:6379/0"

    # Webhook outbox worker (python -m app.worker). Accepted settlement webhooks are stored as QUEUED rows.
    # With inline reconcile on, the API reconciles them right after acknowledging and the worker only takes
    # rows still QUEUED after WEBHOOK_STALE_AFTER_SECONDS (crash or restart). With it off, the worker owns
    # every queued event and picks it up on its next poll.
    WEBHOOK_INLINE_RECONCILE: bool = True
    WEBHOOK_STALE_AFTER_SECONDS: int = Field(default=60, ge=0)
    WEBHOOK_WORKER_POLL_SECONDS: float = Field(default=5.0, gt=0)

    # App Config
    ENV: Literal["development", "production", "testing"] = "development"
    DEBUG_ERRORS: bool = False
    # Browser origins that may call the API and change data. Production must set its own.
    CORS_ORIGINS: list[str] = [
        "http://localhost:3000",
        "http://127.0.0.1:3000",
        "http://localhost:3001",  # Next.js falls back to 3001 when 3000 is taken
        "http://127.0.0.1:3001",
        "http://localhost:8000",
        "http://127.0.0.1:8000",
    ]
    MAX_CSV_UPLOAD_MB: int = 15
    MAX_CSV_ROWS: int = 50000
    RECONCILIATION_TOLERANCE_INR: Decimal = Decimal("1.00")
    FUZZY_MATCH_CONFIDENCE_THRESHOLD: float = 0.90
    RAZORPAY_FETCH_MAX_RETRIES: int = 5
    GST_RATE: Decimal = Decimal("0.18")
    DEFAULT_MDR_RATE: Decimal = Decimal("0.02")
    TDS_194O_RATE: Decimal = Decimal("0.01")
    SETTLEMENT_PENDING_WINDOW_DAYS: int = 5

    # Settlement Q&A Agent & OCR
    LLM_PROVIDER: str = "nvidia"  # "nvidia", "openai", "anthropic", "ollama", or "vllm"
    LLM_API_KEY: str = ""
    LLM_MODEL: str = "meta/llama-3.1-70b-instruct"
    LLM_BASE_URL: str = "https://integrate.api.nvidia.com/v1"

    # OCR / Vision Configuration (Optional for scanned PDFs)
    OCR_API_KEY: str = ""
    OCR_PROVIDER: str = "gemini"  # "gemini", "openai", "ocr_space"
    OCR_GEMINI_MODEL: str = "gemini-1.5-flash"
    OCR_OPENAI_MODEL: str = "gpt-4o-mini"
    OCR_OPENAI_BASE_URL: str = "https://api.openai.com/v1"
    GEMINI_API_KEY: str = ""

    # Feature Flags
    IS_TEST_MODE: bool = False
    ENABLE_DEMO: bool = False

    # Observability & Metrics Configuration
    METRICS_BEARER_TOKEN: str = ""
    METRICS_INTERNAL_IPS: list[str] = [
        "127.0.0.1",
        "::1",
        "localhost",
    ]

    @field_validator("CORS_ORIGINS")
    @classmethod
    def normalize_cors_origins(cls, origins: list[str]) -> list[str]:
        """Matches the form browsers send, so "https://App.example.com/" still works."""
        return [origin.strip().rstrip("/").lower() for origin in origins]

    @model_validator(mode="after")
    def validate_production_invariants(self) -> "Settings":
        """Enforces Issue 06 & Issue 08 acceptance criteria for production environments."""
        if self.ENV == "production":
            if self.IS_TEST_MODE:
                raise ValueError("IS_TEST_MODE must be False in production environments.")

            if self.ENABLE_DEMO:
                raise ValueError("ENABLE_DEMO must be False in production environments.")

            if self.DATABASE_URL.startswith("sqlite"):
                raise ValueError(
                    "Production environment requires an explicit production database (PostgreSQL), SQLite is not permitted."
                )

            # Reject empty or placeholder secrets in production
            invalid_placeholders = {
                "rzp_test_samplekey123",
                "sample_secret_key",
                "sample_webhook_secret_key",
                "rzp_test_your_key_id_here",
                "your_razorpay_key_secret_here",
                "your_webhook_secret_here",
            }

            if (
                not self.RAZORPAY_KEY_ID
                or self.RAZORPAY_KEY_ID in invalid_placeholders
                or "sample" in self.RAZORPAY_KEY_ID
            ):
                raise ValueError("Valid RAZORPAY_KEY_ID must be configured for production.")

            if not self.RAZORPAY_KEY_SECRET or self.RAZORPAY_KEY_SECRET in invalid_placeholders:
                raise ValueError("Valid RAZORPAY_KEY_SECRET must be configured for production.")

            if not self.RAZORPAY_WEBHOOK_SECRET or self.RAZORPAY_WEBHOOK_SECRET in invalid_placeholders:
                raise ValueError("Valid RAZORPAY_WEBHOOK_SECRET must be configured for production.")

            if not self.CORS_ORIGINS:
                raise ValueError("CORS_ORIGINS must list the dashboard's origin in production environments.")
            for origin in self.CORS_ORIGINS:
                _check_production_origin(origin)

        self._validate_encryption_key()
        return self

    def _validate_encryption_key(self) -> None:
        """Fail at startup, not on first secret use, if encrypted secrets have no usable key."""
        secret_fields = (
            self.RAZORPAY_KEY_SECRET,
            self.RAZORPAY_WEBHOOK_SECRET,
            self.LLM_API_KEY,
            self.GEMINI_API_KEY,
            self.OCR_API_KEY,
            self.AUDIT_SIGNING_KEY,
            self.METRICS_BEARER_TOKEN,
        )
        if not any(sealed_blob(secret) is not None for secret in secret_fields):
            return
        try:
            key = base64.urlsafe_b64decode(self.ENCRYPTION_MASTER_KEY.encode("ascii"))
        except (binascii.Error, UnicodeEncodeError):
            key = b""
        if len(key) != 32:
            raise ValueError(
                "ENCRYPTION_MASTER_KEY must be set to urlsafe base64 of 32 bytes when any secret is stored as 'enc:...'."
            )


settings = Settings()
