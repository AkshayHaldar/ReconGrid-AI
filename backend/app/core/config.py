"""Application configuration using Pydantic Settings."""

import base64
import binascii
import re
from decimal import Decimal
from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.core.secret_format import sealed_blob

Role = Literal["ADMIN", "CA_REVIEWER", "READ_ONLY_AUDITOR"]
_SIGNING_KEY_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_SECRET_VALUE_RE = re.compile(r"^[A-Za-z0-9._~+/\-]+=*$")


def is_strong_signing_key(value: str) -> bool:
    return isinstance(value, str) and len(value.encode("utf-8")) >= 32 and bool(_SECRET_VALUE_RE.fullmatch(value))


class ApiCredential(BaseModel):
    """Digest and principal mapping for one configured API bearer credential."""

    token_sha256: str
    user_id: str
    role: Role

    @field_validator("token_sha256")
    @classmethod
    def validate_token_digest(cls, value: str) -> str:
        if not re.fullmatch(r"[a-fA-F0-9]{64}", value):
            raise ValueError("token_sha256 must be a 64-character SHA-256 hex digest.")
        return value.lower()

    @field_validator("user_id")
    @classmethod
    def validate_user_id(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("user_id must not be empty.")
        if len(value) > 255:
            raise ValueError("user_id must not exceed 255 characters.")
        return value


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
    # Dedicated actor-attribution keyring. Keep historical values available for verification.
    ATTRIBUTION_SIGNING_KEY_ID: str = "attribution-primary"
    ATTRIBUTION_SIGNING_KEYRING_JSON: dict[str, str] = Field(default_factory=dict)
    # Archive signing has its own keyring and must never reuse an attribution or certificate key.
    ATTRIBUTION_ARCHIVE_SIGNING_KEY_ID: str = "archive-primary"
    ATTRIBUTION_ARCHIVE_SIGNING_KEYRING_JSON: dict[str, str] = Field(default_factory=dict)
    ATTRIBUTION_ARCHIVE_URL: str = ""
    ATTRIBUTION_ARCHIVE_ALLOWED_HOSTS: list[str] = Field(default_factory=list)
    ATTRIBUTION_ARCHIVE_AUTH_TOKEN: str = ""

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
    CORS_ORIGINS: list[str] = [
        "http://localhost:3000",
        "http://127.0.0.1:3000",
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

    # API Authentication
    API_CREDENTIALS_JSON: list[ApiCredential] = Field(default_factory=list)
    AUTH_DEV_BYPASS: bool = False
    AUTH_DEV_USER_ID: str = ""
    AUTH_DEV_ROLE: Role | None = None

    # Observability & Metrics Configuration
    METRICS_BEARER_TOKEN: str = ""
    METRICS_INTERNAL_IPS: list[str] = [
        "127.0.0.1",
        "::1",
        "localhost",
    ]

    @model_validator(mode="after")
    def validate_production_invariants(self) -> "Settings":
        """Enforces Issue 06 & Issue 08 acceptance criteria for production environments."""
        token_digests = [credential.token_sha256 for credential in self.API_CREDENTIALS_JSON]
        if len(token_digests) != len(set(token_digests)):
            raise ValueError("API_CREDENTIALS_JSON must not contain duplicate token_sha256 values.")

        roles_by_user: dict[str, Role] = {}
        for credential in self.API_CREDENTIALS_JSON:
            previous_role = roles_by_user.setdefault(credential.user_id, credential.role)
            if previous_role != credential.role:
                raise ValueError("All API credentials for a user_id must have the same role.")

        self.AUTH_DEV_USER_ID = self.AUTH_DEV_USER_ID.strip()
        if len(self.AUTH_DEV_USER_ID) > 255:
            raise ValueError("AUTH_DEV_USER_ID must not exceed 255 characters.")

        if self.AUTH_DEV_BYPASS:
            if self.ENV != "development":
                raise ValueError("AUTH_DEV_BYPASS may only be enabled when ENV=development.")
            if not self.AUTH_DEV_USER_ID or self.AUTH_DEV_ROLE is None:
                raise ValueError("AUTH_DEV_USER_ID and AUTH_DEV_ROLE are required when AUTH_DEV_BYPASS is enabled.")

        self._validate_signing_keyring(
            "ATTRIBUTION_SIGNING_KEYRING_JSON",
            self.ATTRIBUTION_SIGNING_KEYRING_JSON,
            self.ATTRIBUTION_SIGNING_KEY_ID,
        )
        self._validate_signing_keyring(
            "ATTRIBUTION_ARCHIVE_SIGNING_KEYRING_JSON",
            self.ATTRIBUTION_ARCHIVE_SIGNING_KEYRING_JSON,
            self.ATTRIBUTION_ARCHIVE_SIGNING_KEY_ID,
        )
        attribution_keys = set(self.ATTRIBUTION_SIGNING_KEYRING_JSON.values())
        archive_keys = set(self.ATTRIBUTION_ARCHIVE_SIGNING_KEYRING_JSON.values())
        if attribution_keys.intersection(archive_keys):
            raise ValueError("Attribution and archive signing key material must be independent.")
        active_attribution_key = self.ATTRIBUTION_SIGNING_KEYRING_JSON.get(self.ATTRIBUTION_SIGNING_KEY_ID)
        if self.AUDIT_SIGNING_KEY and active_attribution_key == self.AUDIT_SIGNING_KEY:
            raise ValueError("The active attribution key must be independent from the audit certificate signing key.")
        if self.AUDIT_SIGNING_KEY and self.AUDIT_SIGNING_KEY in archive_keys:
            raise ValueError("Archive signing keys must be independent from the audit certificate signing key.")
        if self.ATTRIBUTION_ARCHIVE_AUTH_TOKEN and self.ATTRIBUTION_ARCHIVE_AUTH_TOKEN in (
            attribution_keys | archive_keys | {self.AUDIT_SIGNING_KEY}
        ):
            raise ValueError("Archive authentication secret must be independent from signing keys.")
        if self.ATTRIBUTION_ARCHIVE_AUTH_TOKEN and (
            len(self.ATTRIBUTION_ARCHIVE_AUTH_TOKEN.encode("utf-8")) < 32
            or not _SECRET_VALUE_RE.fullmatch(self.ATTRIBUTION_ARCHIVE_AUTH_TOKEN)
        ):
            raise ValueError(
                "ATTRIBUTION_ARCHIVE_AUTH_TOKEN must be a printable bearer-safe secret of at least 32 bytes."
            )
        self._validate_archive_destination()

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

            if not self.API_CREDENTIALS_JSON:
                raise ValueError("API_CREDENTIALS_JSON must contain at least one credential in production.")

        self._validate_encryption_key()
        return self

    @staticmethod
    def _validate_signing_keyring(name: str, ring: dict[str, str], current_key_id: str) -> None:
        if not isinstance(current_key_id, str) or not _SIGNING_KEY_ID_RE.fullmatch(current_key_id):
            raise ValueError(f"{name} current key ID is invalid.")
        for key_id, key in ring.items():
            if not isinstance(key_id, str) or not _SIGNING_KEY_ID_RE.fullmatch(key_id):
                raise ValueError(f"{name} contains an invalid key ID.")
            if not isinstance(key, str) or not key:
                raise ValueError(f"{name} values must be non-empty strings.")
            if not is_strong_signing_key(key):
                raise ValueError(f"{name} values must be printable secrets of at least 32 bytes.")

    @staticmethod
    def _archive_authority(value: str, *, is_url: bool) -> str:
        parsed = urlsplit(value if is_url else f"//{value}")
        if is_url:
            if parsed.scheme.lower() != "https" or parsed.path not in ("", "/") or parsed.query or parsed.fragment:
                raise ValueError("ATTRIBUTION_ARCHIVE_URL must be an HTTPS origin without a path, query, or fragment.")
            if parsed.username is not None or parsed.password is not None:
                raise ValueError("ATTRIBUTION_ARCHIVE_URL must not contain credentials.")
        elif (
            parsed.path or parsed.query or parsed.fragment or parsed.username is not None or parsed.password is not None
        ):
            raise ValueError("ATTRIBUTION_ARCHIVE_ALLOWED_HOSTS entries must be host names with optional ports.")
        hostname = parsed.hostname
        if not hostname:
            raise ValueError("Archive destination must contain a host.")
        if "*" in hostname:
            raise ValueError("Archive destination allowlist does not support wildcard hosts.")
        try:
            hostname = hostname.encode("idna").decode("ascii")
        except UnicodeError as exc:
            raise ValueError("Archive destination host is invalid.") from exc
        try:
            port = parsed.port
        except ValueError as exc:
            raise ValueError("Archive destination contains an invalid port.") from exc
        normalized_host = hostname.lower().rstrip(".")
        return f"{normalized_host}:{port}" if port and port != 443 else normalized_host

    def _validate_archive_destination(self) -> None:
        if not self.ATTRIBUTION_ARCHIVE_URL:
            return
        destination = self._archive_authority(self.ATTRIBUTION_ARCHIVE_URL, is_url=True)
        allowed = {self._archive_authority(host, is_url=False) for host in self.ATTRIBUTION_ARCHIVE_ALLOWED_HOSTS}
        if destination not in allowed:
            raise ValueError("ATTRIBUTION_ARCHIVE_URL host must exactly match ATTRIBUTION_ARCHIVE_ALLOWED_HOSTS.")
        if not self.ATTRIBUTION_ARCHIVE_AUTH_TOKEN:
            raise ValueError("ATTRIBUTION_ARCHIVE_AUTH_TOKEN is required when an archive destination is configured.")
        if self.ATTRIBUTION_ARCHIVE_SIGNING_KEY_ID not in self.ATTRIBUTION_ARCHIVE_SIGNING_KEYRING_JSON:
            raise ValueError("The current archive signing key must be present in its keyring.")

    def _validate_encryption_key(self) -> None:
        """Fail at startup, not on the first Razorpay call, if encrypted secrets have no usable key."""
        if not any(
            sealed_blob(secret) is not None for secret in (self.RAZORPAY_KEY_SECRET, self.RAZORPAY_WEBHOOK_SECRET)
        ):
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
