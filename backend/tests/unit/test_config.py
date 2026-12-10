"""Unit tests for configuration invariants (Issue 06) and demo route protections (Issue 08)."""

import base64
import hashlib

import pytest
from httpx import ASGITransport
from pydantic import ValidationError

from app.core.config import ApiCredential, Settings, settings
from app.core.credential_provisioning import generate_api_token, token_digest
from app.main import app
from tests.api_client import authenticated_client


def test_default_settings_are_secure():
    """Validates Issue 06 acceptance criteria: IS_TEST_MODE is False and no sample secrets."""
    s = Settings(
        _env_file=None,
        RAZORPAY_KEY_ID="",
        RAZORPAY_KEY_SECRET="",
        RAZORPAY_WEBHOOK_SECRET="",
        IS_TEST_MODE=False,
        ENABLE_DEMO=False,
    )
    assert s.IS_TEST_MODE is False
    assert s.ENABLE_DEMO is False
    assert s.AUTH_DEV_BYPASS is False
    assert s.API_CREDENTIALS_JSON == []
    assert s.RAZORPAY_KEY_ID == ""
    assert s.RAZORPAY_KEY_SECRET == ""
    assert s.RAZORPAY_WEBHOOK_SECRET == ""


def test_attribution_keyring_requires_valid_ids_and_strong_current_key():
    with pytest.raises(ValidationError, match="current key ID is invalid"):
        Settings(
            _env_file=None,
            ATTRIBUTION_SIGNING_KEY_ID="bad key",
            ATTRIBUTION_SIGNING_KEYRING_JSON={"bad key": "x" * 40},
        )

    with pytest.raises(ValidationError, match="at least 32 bytes"):
        Settings(
            _env_file=None,
            ATTRIBUTION_SIGNING_KEY_ID="attribution-primary",
            ATTRIBUTION_SIGNING_KEYRING_JSON={"attribution-primary": "short"},
        )

    with pytest.raises(ValidationError, match="current key ID is invalid"):
        Settings(_env_file=None, ATTRIBUTION_SIGNING_KEY_ID="invalid key")

    legacy_key = "legacy-certificate-key-material-32-bytes"
    compatible = Settings(
        _env_file=None,
        AUDIT_SIGNING_KEY=legacy_key,
        ATTRIBUTION_SIGNING_KEY_ID="new-attribution-key",
        ATTRIBUTION_SIGNING_KEYRING_JSON={
            "legacy-attribution-key": legacy_key,
            "new-attribution-key": "n" * 40,
        },
    )
    assert compatible.ATTRIBUTION_SIGNING_KEYRING_JSON["legacy-attribution-key"] == legacy_key

    with pytest.raises(ValidationError, match="active attribution key"):
        Settings(
            _env_file=None,
            AUDIT_SIGNING_KEY=legacy_key,
            ATTRIBUTION_SIGNING_KEY_ID="legacy-attribution-key",
            ATTRIBUTION_SIGNING_KEYRING_JSON={"legacy-attribution-key": legacy_key},
        )


def test_user_ids_are_limited_after_whitespace_is_trimmed():
    credential = ApiCredential(
        token_sha256="a" * 64,
        user_id=f" {'u' * 255} ",
        role="ADMIN",
    )
    assert credential.user_id == "u" * 255

    with pytest.raises(ValidationError, match="255 characters"):
        ApiCredential(token_sha256="a" * 64, user_id=f" {'u' * 256} ", role="ADMIN")

    configured = Settings(
        _env_file=None,
        AUTH_DEV_BYPASS=True,
        AUTH_DEV_USER_ID=f" {'u' * 255} ",
        AUTH_DEV_ROLE="ADMIN",
    )
    assert configured.AUTH_DEV_USER_ID == "u" * 255
    with pytest.raises(ValidationError, match="AUTH_DEV_USER_ID"):
        Settings(
            _env_file=None,
            AUTH_DEV_BYPASS=True,
            AUTH_DEV_USER_ID=f" {'u' * 256} ",
            AUTH_DEV_ROLE="ADMIN",
        )


def test_all_historical_attribution_and_archive_keys_must_be_strong():
    with pytest.raises(ValidationError, match="at least 32 bytes"):
        Settings(
            _env_file=None,
            ATTRIBUTION_SIGNING_KEY_ID="current",
            ATTRIBUTION_SIGNING_KEYRING_JSON={"current": "a" * 40, "historical": "h" * 31},
        )

    with pytest.raises(ValidationError, match="at least 32 bytes"):
        Settings(
            _env_file=None,
            ATTRIBUTION_SIGNING_KEY_ID="current",
            ATTRIBUTION_SIGNING_KEYRING_JSON={"current": "a" * 40},
            ATTRIBUTION_ARCHIVE_SIGNING_KEY_ID="archive-current",
            ATTRIBUTION_ARCHIVE_SIGNING_KEYRING_JSON={
                "archive-current": "b" * 40,
                "archive-historical": "h" * 31,
            },
        )


def test_archive_destination_requires_https_allowlist_auth_and_independent_key():
    base = {
        "ATTRIBUTION_SIGNING_KEY_ID": "attribution-primary",
        "ATTRIBUTION_SIGNING_KEYRING_JSON": {"attribution-primary": "a" * 40},
        "ATTRIBUTION_ARCHIVE_SIGNING_KEY_ID": "archive-primary",
        "ATTRIBUTION_ARCHIVE_SIGNING_KEYRING_JSON": {"archive-primary": "b" * 40},
        "ATTRIBUTION_ARCHIVE_AUTH_TOKEN": "c" * 40,
        "ATTRIBUTION_ARCHIVE_ALLOWED_HOSTS": ["archive.example.test"],
    }

    configured = Settings(_env_file=None, ATTRIBUTION_ARCHIVE_URL="https://archive.example.test", **base)
    assert configured.ATTRIBUTION_ARCHIVE_URL == "https://archive.example.test"

    with pytest.raises(ValidationError, match="HTTPS origin"):
        Settings(_env_file=None, ATTRIBUTION_ARCHIVE_URL="http://archive.example.test", **base)

    with pytest.raises(ValidationError, match="exactly match"):
        Settings(
            _env_file=None,
            ATTRIBUTION_ARCHIVE_URL="https://unlisted.example.test",
            **base,
        )

    with pytest.raises(ValidationError, match="independent"):
        Settings(
            _env_file=None,
            ATTRIBUTION_ARCHIVE_URL="https://archive.example.test",
            **{
                **base,
                "ATTRIBUTION_ARCHIVE_SIGNING_KEYRING_JSON": {"archive-primary": "a" * 40},
            },
        )


def test_production_rejects_test_mode():
    """Validates that IS_TEST_MODE=True is rejected when ENV=production."""
    with pytest.raises(ValidationError, match="IS_TEST_MODE must be False in production"):
        Settings(
            _env_file=None,
            ENV="production",
            IS_TEST_MODE=True,
            DATABASE_URL="postgresql+asyncpg://user:pass@host/db",
            RAZORPAY_KEY_ID="rzp_live_realprod123",
            RAZORPAY_KEY_SECRET="sec_realprod123",
            RAZORPAY_WEBHOOK_SECRET="whsec_realprod123",
        )


def test_production_rejects_demo_mode():
    """Validates that ENABLE_DEMO=True is rejected when ENV=production."""
    with pytest.raises(ValidationError, match="ENABLE_DEMO must be False in production"):
        Settings(
            _env_file=None,
            ENV="production",
            IS_TEST_MODE=False,
            ENABLE_DEMO=True,
            DATABASE_URL="postgresql+asyncpg://user:pass@host/db",
            RAZORPAY_KEY_ID="rzp_live_realprod123",
            RAZORPAY_KEY_SECRET="sec_realprod123",
            RAZORPAY_WEBHOOK_SECRET="whsec_realprod123",
        )


def test_production_rejects_sqlite():
    """Validates that SQLite is rejected when ENV=production."""
    with pytest.raises(ValidationError, match="requires an explicit production database"):
        Settings(
            _env_file=None,
            ENV="production",
            IS_TEST_MODE=False,
            DATABASE_URL="sqlite+aiosqlite:///./prod.db",
            RAZORPAY_KEY_ID="rzp_live_realprod123",
            RAZORPAY_KEY_SECRET="sec_realprod123",
            RAZORPAY_WEBHOOK_SECRET="whsec_realprod123",
        )


def test_production_rejects_placeholder_credentials():
    """Validates that placeholder/sample keys are rejected when ENV=production."""
    with pytest.raises(ValidationError, match="Valid RAZORPAY_KEY_ID must be configured"):
        Settings(
            _env_file=None,
            ENV="production",
            IS_TEST_MODE=False,
            DATABASE_URL="postgresql+asyncpg://user:pass@host/db",
            RAZORPAY_KEY_ID="rzp_test_samplekey123",
            RAZORPAY_KEY_SECRET="sample_secret_key",
            RAZORPAY_WEBHOOK_SECRET="sample_webhook_secret_key",
        )


def test_production_accepts_valid_configuration():
    """Validates that valid production parameters pass validation cleanly."""
    s = Settings(
        _env_file=None,
        ENV="production",
        IS_TEST_MODE=False,
        ENABLE_DEMO=False,
        DATABASE_URL="postgresql+asyncpg://user:pass@host/db",
        RAZORPAY_KEY_ID="rzp_live_realprod123",
        RAZORPAY_KEY_SECRET="sec_realprod123",
        RAZORPAY_WEBHOOK_SECRET="whsec_realprod123",
        API_CREDENTIALS_JSON=[
            ApiCredential(
                token_sha256="0" * 64,
                user_id="test:production-config",
                role="ADMIN",
            )
        ],
    )
    assert s.ENV == "production"
    assert s.IS_TEST_MODE is False
    assert s.ENABLE_DEMO is False


def test_production_requires_api_credentials():
    with pytest.raises(ValidationError, match="API_CREDENTIALS_JSON must contain"):
        Settings(
            _env_file=None,
            ENV="production",
            IS_TEST_MODE=False,
            ENABLE_DEMO=False,
            DATABASE_URL="postgresql+asyncpg://user:pass@host/db",
            RAZORPAY_KEY_ID="rzp_live_realprod123",
            RAZORPAY_KEY_SECRET="sec_realprod123",
            RAZORPAY_WEBHOOK_SECRET="whsec_realprod123",
        )


def test_api_credential_configuration_rejects_duplicate_tokens_and_role_conflicts():
    first = ApiCredential(token_sha256="a" * 64, user_id="org:user-1", role="CA_REVIEWER")
    with pytest.raises(ValidationError, match="duplicate token_sha256"):
        Settings(_env_file=None, API_CREDENTIALS_JSON=[first, first])

    with pytest.raises(ValidationError, match="same role"):
        Settings(
            _env_file=None,
            API_CREDENTIALS_JSON=[
                ApiCredential(token_sha256="a" * 64, user_id="org:user-1", role="CA_REVIEWER"),
                ApiCredential(token_sha256="b" * 64, user_id="org:user-1", role="ADMIN"),
            ],
        )


def test_api_credentials_json_environment_value_is_parsed(monkeypatch):
    monkeypatch.setenv(
        "API_CREDENTIALS_JSON",
        '[{"token_sha256":"' + "a" * 64 + '","user_id":"org:user-1","role":"ADMIN"}]',
    )
    settings_from_env = Settings(_env_file=None, ENV="development")
    assert settings_from_env.API_CREDENTIALS_JSON[0].user_id == "org:user-1"
    assert settings_from_env.API_CREDENTIALS_JSON[0].role == "ADMIN"


def test_generated_api_token_is_32_random_bytes_and_digest_only():
    token = generate_api_token()
    digest = token_digest(token)

    assert len(base64.urlsafe_b64decode(token + "=" * (-len(token) % 4))) == 32
    assert len(digest) == 64
    assert digest == hashlib.sha256(token.encode("utf-8")).hexdigest()


@pytest.mark.asyncio
async def test_demo_routes_blocked_when_demo_disabled():
    """Validates Issue 08: /demo/* routes return 403 when ENABLE_DEMO=False."""
    original_demo = settings.ENABLE_DEMO
    original_env = settings.ENV
    try:
        settings.ENABLE_DEMO = False
        settings.ENV = "development"

        transport = ASGITransport(app=app)
        async with authenticated_client(transport=transport, base_url="http://test") as client:
            resp = await client.post("/api/v1/demo/reset")
            assert resp.status_code == 403
            data = resp.json()
            assert data["error"]["code"] == "DEMO_MODE_DISABLED"

            resp_statement = await client.get("/api/v1/demo/sample-statement?bank=HDFC")
            assert resp_statement.status_code == 403
    finally:
        settings.ENABLE_DEMO = original_demo
        settings.ENV = original_env


@pytest.mark.asyncio
async def test_demo_routes_blocked_in_production():
    """Validates Issue 08: /demo/* routes return 403 when ENV=production even if ENABLE_DEMO=True."""
    original_demo = settings.ENABLE_DEMO
    original_env = settings.ENV
    try:
        settings.ENABLE_DEMO = True
        settings.ENV = "production"

        transport = ASGITransport(app=app)
        async with authenticated_client(transport=transport, base_url="http://test") as client:
            resp = await client.post("/api/v1/demo/reset")
            assert resp.status_code == 403
            data = resp.json()
            assert data["error"]["code"] == "DEMO_MODE_FORBIDDEN_IN_PRODUCTION"
    finally:
        settings.ENABLE_DEMO = original_demo
        settings.ENV = original_env


@pytest.mark.asyncio
async def test_demo_routes_allowed_when_enabled():
    """Validates that in non-production environments with ENABLE_DEMO=True, demo routes succeed."""
    original_demo = settings.ENABLE_DEMO
    original_env = settings.ENV
    try:
        settings.ENABLE_DEMO = True
        settings.ENV = "development"

        transport = ASGITransport(app=app)
        async with authenticated_client(transport=transport, base_url="http://test") as client:
            resp = await client.get("/api/v1/demo/sample-statement?bank=HDFC")
            assert resp.status_code == 200
            assert "Date,Chq/Ref No.,Narration" in resp.text
    finally:
        settings.ENABLE_DEMO = original_demo
        settings.ENV = original_env
