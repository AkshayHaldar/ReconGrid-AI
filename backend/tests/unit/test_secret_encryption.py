"""Secret encryption helpers and masking."""

import base64
import os

import pytest

from app.core import security
from app.core.config import settings


@pytest.fixture
def master_key(monkeypatch):
    key = base64.urlsafe_b64encode(os.urandom(32)).decode()
    monkeypatch.setattr(settings, "ENCRYPTION_MASTER_KEY", key)
    return key


def test_roundtrip(master_key):
    token = security.encrypt_secret("super-secret-value")
    assert token.startswith("enc:")
    assert "super-secret-value" not in token
    assert security.decrypt_secret(token) == "super-secret-value"


def test_same_plaintext_encrypts_differently(master_key):
    assert security.encrypt_secret("abc") != security.encrypt_secret("abc")


def test_wrong_key_is_rejected(master_key, monkeypatch):
    token = security.encrypt_secret("abc")
    monkeypatch.setattr(settings, "ENCRYPTION_MASTER_KEY", base64.urlsafe_b64encode(os.urandom(32)).decode())
    with pytest.raises(ValueError):
        security.decrypt_secret(token)


def test_tampered_token_is_rejected(master_key):
    token = security.encrypt_secret("abc")
    with pytest.raises(ValueError):
        security.decrypt_secret(token[:-4] + "AAAA")


def test_missing_or_short_key(monkeypatch):
    monkeypatch.setattr(settings, "ENCRYPTION_MASTER_KEY", "")
    with pytest.raises(ValueError):
        security.encrypt_secret("abc")
    monkeypatch.setattr(settings, "ENCRYPTION_MASTER_KEY", base64.urlsafe_b64encode(b"short").decode())
    with pytest.raises(ValueError):
        security.encrypt_secret("abc")


def test_resolve_secret_passes_plaintext_through(master_key):
    assert security.resolve_secret("plain") == "plain"
    assert security.resolve_secret(security.encrypt_secret("hidden")) == "hidden"


def test_mask_secret_format():
    masked = security.mask_secret("rzp_test_ABCDEFGHIJ1a2b")
    assert masked.startswith("rzp_test")
    assert masked.endswith("1a2b")
    assert "ABCDEFGHIJ" not in masked
    assert len(masked) == len("rzp_test_ABCDEFGHIJ1a2b")


def test_mask_secret_short_and_empty():
    assert security.mask_secret("") == ""
    assert "abc" not in security.mask_secret("abc")


def test_plaintext_that_starts_with_enc_prefix_is_returned_as_is(master_key):
    # Too short to be nonce + tag, so it cannot be ciphertext.
    assert security.resolve_secret("enc:my-plain-secret") == "enc:my-plain-secret"
    assert security.resolve_secret("enc:") == "enc:"


def test_real_ciphertext_with_wrong_key_still_raises(master_key, monkeypatch):
    token = security.encrypt_secret("abc")
    monkeypatch.setattr(settings, "ENCRYPTION_MASTER_KEY", base64.urlsafe_b64encode(os.urandom(32)).decode())
    with pytest.raises(ValueError):
        security.resolve_secret(token)


def test_mask_secret_zero_suffix_does_not_leak_the_value():
    masked = security.mask_secret("rzp_test_ABCDEFGHIJ1a2b", visible_suffix=0)
    assert "ABCDEFGHIJ" not in masked
    assert "1a2b" not in masked
    assert masked.startswith("rzp_test")
    assert len(masked) == len("rzp_test_ABCDEFGHIJ1a2b")


def test_settings_reject_encrypted_secret_without_master_key():
    from app.core.config import Settings

    token_like = "enc:" + base64.urlsafe_b64encode(os.urandom(40)).decode()
    with pytest.raises(ValueError, match="ENCRYPTION_MASTER_KEY"):
        Settings(RAZORPAY_KEY_SECRET=token_like, ENCRYPTION_MASTER_KEY="", _env_file=None)
    good = base64.urlsafe_b64encode(os.urandom(32)).decode()
    Settings(RAZORPAY_KEY_SECRET=token_like, ENCRYPTION_MASTER_KEY=good, _env_file=None)
    # Plaintext secrets need no key.
    Settings(RAZORPAY_KEY_SECRET="plain", ENCRYPTION_MASTER_KEY="", _env_file=None)


@pytest.mark.parametrize(
    "field_name",
    [
        "RAZORPAY_KEY_SECRET",
        "RAZORPAY_WEBHOOK_SECRET",
        "LLM_API_KEY",
        "GEMINI_API_KEY",
        "OCR_API_KEY",
        "AUDIT_SIGNING_KEY",
        "METRICS_BEARER_TOKEN",
    ],
)
def test_settings_require_master_key_for_every_encrypted_secret_field(field_name):
    from app.core.config import Settings

    token_like = "enc:" + base64.urlsafe_b64encode(os.urandom(40)).decode()
    short_key = base64.urlsafe_b64encode(b"short").decode()
    good_key = base64.urlsafe_b64encode(os.urandom(32)).decode()

    with pytest.raises(ValueError, match="ENCRYPTION_MASTER_KEY"):
        Settings(**{field_name: token_like, "ENCRYPTION_MASTER_KEY": "", "_env_file": None})

    with pytest.raises(ValueError, match="ENCRYPTION_MASTER_KEY"):
        Settings(**{field_name: token_like, "ENCRYPTION_MASTER_KEY": short_key, "_env_file": None})

    s = Settings(**{field_name: token_like, "ENCRYPTION_MASTER_KEY": good_key, "_env_file": None})
    assert getattr(s, field_name) == token_like


def test_production_invariants_compatible_with_encrypted_secrets():
    from app.core.config import Settings

    token_like = "enc:" + base64.urlsafe_b64encode(os.urandom(40)).decode()
    good_key = base64.urlsafe_b64encode(os.urandom(32)).decode()

    s = Settings(
        _env_file=None,
        ENV="production",
        CORS_ORIGINS=["https://app.example.com"],
        IS_TEST_MODE=False,
        ENABLE_DEMO=False,
        DATABASE_URL="postgresql+asyncpg://user:pass@host/db",
        ENCRYPTION_MASTER_KEY=good_key,
        RAZORPAY_KEY_ID="rzp_live_realprod123",
        RAZORPAY_KEY_SECRET=token_like,
        RAZORPAY_WEBHOOK_SECRET=token_like,
        LLM_API_KEY=token_like,
        GEMINI_API_KEY=token_like,
        OCR_API_KEY=token_like,
        AUDIT_SIGNING_KEY=token_like,
        METRICS_BEARER_TOKEN=token_like,
    )
    assert s.ENV == "production"


@pytest.mark.asyncio
async def test_encrypted_llm_api_key_decrypted_for_openai_and_anthropic(master_key, monkeypatch):
    from unittest.mock import AsyncMock, MagicMock, patch

    from app.services import settlement_qa

    encrypted_key = security.encrypt_secret("sk-real-llm-secret")
    monkeypatch.setattr(settings, "LLM_API_KEY", encrypted_key)
    monkeypatch.setattr(settings, "LLM_PROVIDER", "openai")
    monkeypatch.setattr(settings, "LLM_BASE_URL", "https://api.openai.com/v1")

    assert settlement_qa._is_llm_configured() is True

    agent = settlement_qa.SettlementQaAgent(AsyncMock())

    openai_resp = MagicMock(status_code=200)
    openai_resp.json.return_value = {"choices": [{"message": {"content": "ok-openai"}}]}
    post_mock = AsyncMock(return_value=openai_resp)

    with patch("httpx.AsyncClient.post", post_mock):
        out = await agent._post_llm_chat(
            system_prompt="sys",
            messages=[{"role": "user", "content": "hi"}],
            anthropic_max_tokens=100,
        )
    assert out == "ok-openai"
    assert post_mock.call_args.kwargs["headers"]["Authorization"] == "Bearer sk-real-llm-secret"

    monkeypatch.setattr(settings, "LLM_PROVIDER", "anthropic")
    monkeypatch.setattr(settings, "LLM_BASE_URL", "")
    anthropic_resp = MagicMock(status_code=200)
    anthropic_resp.json.return_value = {"content": [{"text": "ok-anthropic"}]}
    post_anthropic = AsyncMock(return_value=anthropic_resp)

    with patch("httpx.AsyncClient.post", post_anthropic):
        out = await agent._post_llm_chat(
            system_prompt="sys",
            messages=[{"role": "user", "content": "hi"}],
            anthropic_max_tokens=100,
        )
    assert out == "ok-anthropic"
    assert post_anthropic.call_args.kwargs["headers"]["x-api-key"] == "sk-real-llm-secret"


def test_encrypted_llm_empty_string_is_not_configured(master_key, monkeypatch):
    from app.services import settlement_qa

    monkeypatch.setattr(settings, "LLM_PROVIDER", "openai")
    monkeypatch.setattr(settings, "LLM_API_KEY", security.encrypt_secret("   "))
    assert settlement_qa._is_llm_configured() is False


def test_encrypted_ocr_keys_decrypted_at_runtime(master_key, monkeypatch):
    from app.utils.pdf_parser import BankPdfParser

    monkeypatch.setattr(settings, "GEMINI_API_KEY", security.encrypt_secret("gem-plaintext"))
    monkeypatch.setattr(settings, "OCR_API_KEY", security.encrypt_secret("ocr-plaintext"))
    monkeypatch.setattr(settings, "LLM_API_KEY", security.encrypt_secret("llm-plaintext"))

    monkeypatch.setattr(settings, "OCR_PROVIDER", "gemini")
    assert BankPdfParser._resolve_ocr_provider_and_key() == ("gemini", "gem-plaintext")

    monkeypatch.setattr(settings, "OCR_PROVIDER", "openai")
    assert BankPdfParser._resolve_ocr_provider_and_key() == ("openai", "ocr-plaintext")

    monkeypatch.setattr(settings, "OCR_API_KEY", "")
    assert BankPdfParser._resolve_ocr_provider_and_key() == ("openai", "llm-plaintext")

    monkeypatch.setattr(settings, "OCR_API_KEY", security.encrypt_secret("ocr-space-plaintext"))
    monkeypatch.setattr(settings, "OCR_PROVIDER", "ocr_space")
    assert BankPdfParser._resolve_ocr_provider_and_key() == ("ocr_space", "ocr-space-plaintext")


def test_encrypted_ocr_fallback_in_parse_pdf(master_key, monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import MagicMock, patch

    from app.utils.pdf_parser import BankPdfParser

    empty_page = MagicMock()
    empty_page.extract_tables.return_value = []
    empty_page.extract_text.return_value = ""
    fake_pdf = SimpleNamespace(pages=[empty_page])
    fake_ctx = MagicMock()
    fake_ctx.__enter__.return_value = fake_pdf
    fake_ctx.__exit__.return_value = False

    monkeypatch.setattr(settings, "OCR_API_KEY", security.encrypt_secret(""))
    monkeypatch.setattr(settings, "GEMINI_API_KEY", "")
    monkeypatch.setattr(settings, "LLM_API_KEY", "")

    with (
        patch.object(BankPdfParser, "decrypt_pdf_bytes", return_value=b"%PDF-fake"),
        patch("pdfplumber.open", return_value=fake_ctx),
        patch.object(BankPdfParser, "_extract_via_ocr", return_value=[{"row_index": 1}]) as ocr_mock,
    ):
        assert BankPdfParser.parse_pdf(b"%PDF-fake") == []
        ocr_mock.assert_not_called()

    monkeypatch.setattr(settings, "OCR_API_KEY", security.encrypt_secret("real-ocr-key"))
    with (
        patch.object(BankPdfParser, "decrypt_pdf_bytes", return_value=b"%PDF-fake"),
        patch("pdfplumber.open", return_value=fake_ctx),
        patch.object(BankPdfParser, "_extract_via_ocr", return_value=[{"row_index": 1}]) as ocr_mock,
    ):
        assert BankPdfParser.parse_pdf(b"%PDF-fake") == [{"row_index": 1}]
        ocr_mock.assert_called_once()


@pytest.mark.asyncio
async def test_encrypted_audit_signing_key_used_for_certificate(master_key, monkeypatch):
    import hashlib
    import hmac
    import json
    from unittest.mock import AsyncMock, MagicMock, patch

    from httpx import ASGITransport, AsyncClient

    from app.core.database import get_db
    from app.main import app
    from app.services.reconciliation import AuditChainResult

    monkeypatch.setattr(settings, "AUDIT_SIGNING_KEY", security.encrypt_secret("hmac-plain-secret"))

    fake_result = AuditChainResult(
        status="VERIFIED",
        tampered=False,
        total_records=1,
        verified_records=1,
        chain_head="a" * 64,
    )

    async def _override_db():
        yield MagicMock()

    app.dependency_overrides[get_db] = _override_db
    try:
        with patch(
            "app.api.v1.reconciliation.verify_batch_audit_chain",
            AsyncMock(return_value=fake_result),
        ):
            async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
                resp = await client.get("/api/v1/reconciliation/batch-enc/audit-certificate")
    finally:
        app.dependency_overrides.pop(get_db, None)

    assert resp.status_code == 200
    cert = resp.json()
    assert cert["signed"] is True
    body = {k: v for k, v in cert.items() if k not in {"content_sha256", "signed", "signature_algorithm", "signature"}}
    canonical = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")
    assert cert["signature"] == hmac.new(b"hmac-plain-secret", canonical, hashlib.sha256).hexdigest()


@pytest.mark.asyncio
async def test_encrypted_metrics_bearer_token_decrypted_in_guard(master_key, monkeypatch):
    from httpx import ASGITransport, AsyncClient

    from app.main import app

    encrypted = security.encrypt_secret("metrics-plain-token")
    monkeypatch.setattr(settings, "METRICS_BEARER_TOKEN", encrypted)

    transport = ASGITransport(app=app, client=("8.8.8.8", 45000))
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        # Ciphertext itself must NOT be accepted as a valid bearer token
        resp_cipher = await client.get("/metrics", headers={"Authorization": f"Bearer {encrypted}"})
        assert resp_cipher.status_code == 401

        # Decrypted plaintext token is accepted
        resp_plain = await client.get("/metrics", headers={"Authorization": "Bearer metrics-plain-token"})
        assert resp_plain.status_code == 200


@pytest.mark.asyncio
async def test_undecryptable_metrics_bearer_token_fails_closed_for_external_but_allows_internal(
    master_key, monkeypatch
):
    from httpx import ASGITransport, AsyncClient

    from app.main import app

    stale_token = security.encrypt_secret("metrics-old-token")
    # Rotate master key so METRICS_BEARER_TOKEN can no longer be decrypted
    monkeypatch.setattr(settings, "ENCRYPTION_MASTER_KEY", base64.urlsafe_b64encode(os.urandom(32)).decode())
    monkeypatch.setattr(settings, "METRICS_BEARER_TOKEN", stale_token)

    external_transport = ASGITransport(app=app, client=("8.8.8.8", 45000))
    async with AsyncClient(transport=external_transport, base_url="http://test") as client:
        # Must fail closed (401), not raise 500 or treat stale token as blank
        resp_no_auth = await client.get("/metrics")
        assert resp_no_auth.status_code == 401

        resp_stale = await client.get("/metrics", headers={"Authorization": f"Bearer {stale_token}"})
        assert resp_stale.status_code == 401

        resp_plaintext = await client.get("/metrics", headers={"Authorization": "Bearer metrics-old-token"})
        assert resp_plaintext.status_code == 401

    internal_transport = ASGITransport(app=app, client=("127.0.0.1", 54321))
    async with AsyncClient(transport=internal_transport, base_url="http://test") as client:
        # Internal IP bypass still succeeds without raising HTTP 500
        resp_internal = await client.get("/metrics")
        assert resp_internal.status_code == 200


@pytest.mark.asyncio
async def test_stale_or_tampered_llm_key_falls_back_to_deterministic_qa(master_key, monkeypatch):
    from datetime import UTC, datetime
    from decimal import Decimal
    from unittest.mock import AsyncMock

    from app.models.bank_transaction import BankTransaction
    from app.models.razorpay_settlement import RazorpaySettlement
    from app.models.reconciliation_log import ReconciliationLog
    from app.services import settlement_qa

    stale_token = security.encrypt_secret("sk-old-key")
    # Rotate master key so stale_token can no longer be decrypted
    monkeypatch.setattr(settings, "ENCRYPTION_MASTER_KEY", base64.urlsafe_b64encode(os.urandom(32)).decode())
    monkeypatch.setattr(settings, "LLM_PROVIDER", "openai")
    monkeypatch.setattr(settings, "LLM_API_KEY", stale_token)

    assert settlement_qa._is_llm_configured() is False

    now = datetime.now(UTC)
    bank = BankTransaction(
        id="b_stale",
        row_hash="h_stale",
        date=now,
        amount=Decimal("50000.00"),
        direction="CREDIT",
        utr="CMS999999",
        description="CMS/999999/PAYOUT",
    )
    rzp = RazorpaySettlement(
        id="r_stale",
        settlement_id="setl_stale_test",
        amount=Decimal("50000.00"),
        gross_amount=Decimal("50000.00"),
        fees=Decimal("0.00"),
        tax=Decimal("0.00"),
        utr="CMS999999",
        settlement_created_at=now,
    )
    log = ReconciliationLog(
        id="l_stale",
        bank_tx_id="b_stale",
        rzp_settlement_id="r_stale",
        match_status="MATCHED",
        match_tier="TIER_1",
        delta_amount=Decimal("0.00"),
        diagnostic_type="EXACT_MATCH",
        diagnostic_note="Exact match",
        bank_transaction=bank,
        rzp_settlement=rzp,
        matched_at=now,
    )

    repo = AsyncMock()
    repo.find_reconciliation_record.return_value = log
    repo.log_interaction = AsyncMock()
    agent = settlement_qa.SettlementQaAgent(repo)

    res = await agent.answer_query("Explain setl_stale_test")
    assert "setl_stale_test" in res.answer
    assert "exact match" in res.answer.lower()

    # No-record general query also degrades cleanly instead of raising
    repo.find_reconciliation_record.return_value = None
    res_general = await agent.answer_query("Tell me something unknown")
    assert "No record found" in res_general.answer


@pytest.mark.asyncio
async def test_local_llm_ignores_stale_api_key(master_key, monkeypatch):
    from unittest.mock import AsyncMock, MagicMock, patch

    from app.services import settlement_qa

    stale_token = security.encrypt_secret("sk-old-cloud-key")
    monkeypatch.setattr(settings, "ENCRYPTION_MASTER_KEY", base64.urlsafe_b64encode(os.urandom(32)).decode())
    monkeypatch.setattr(settings, "LLM_PROVIDER", "ollama")
    monkeypatch.setattr(settings, "LLM_BASE_URL", "http://localhost:11434/v1")
    monkeypatch.setattr(settings, "LLM_API_KEY", stale_token)

    assert settlement_qa._is_llm_configured() is True

    agent = settlement_qa.SettlementQaAgent(AsyncMock())
    ollama_resp = MagicMock(status_code=200)
    ollama_resp.json.return_value = {"choices": [{"message": {"content": "ok-ollama"}}]}
    post_mock = AsyncMock(return_value=ollama_resp)

    with patch("httpx.AsyncClient.post", post_mock):
        out = await agent._post_llm_chat(
            system_prompt="sys",
            messages=[{"role": "user", "content": "hi"}],
            anthropic_max_tokens=100,
        )
    assert out == "ok-ollama"
    assert "Authorization" not in post_mock.call_args.kwargs["headers"]


def test_stale_ocr_key_does_not_block_valid_gemini_key_in_parse_pdf(master_key, monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import MagicMock, patch

    from app.utils.pdf_parser import BankPdfParser

    stale_ocr = security.encrypt_secret("old-ocr-key")
    # Rotate master key, then encrypt a fresh Gemini key under the new master key
    new_key = base64.urlsafe_b64encode(os.urandom(32)).decode()
    monkeypatch.setattr(settings, "ENCRYPTION_MASTER_KEY", new_key)
    valid_gemini = security.encrypt_secret("gem-valid-key")

    empty_page = MagicMock()
    empty_page.extract_tables.return_value = []
    empty_page.extract_text.return_value = ""
    fake_pdf = SimpleNamespace(pages=[empty_page])
    fake_ctx = MagicMock()
    fake_ctx.__enter__.return_value = fake_pdf
    fake_ctx.__exit__.return_value = False

    monkeypatch.setattr(settings, "OCR_PROVIDER", "gemini")
    monkeypatch.setattr(settings, "OCR_API_KEY", stale_ocr)
    monkeypatch.setattr(settings, "GEMINI_API_KEY", valid_gemini)
    monkeypatch.setattr(settings, "LLM_API_KEY", "")

    assert BankPdfParser._resolve_ocr_provider_and_key() == ("gemini", "gem-valid-key")

    with (
        patch.object(BankPdfParser, "decrypt_pdf_bytes", return_value=b"%PDF-fake"),
        patch("pdfplumber.open", return_value=fake_ctx),
        patch.object(BankPdfParser, "_extract_via_ocr", return_value=[{"row_index": 1}]) as ocr_mock,
    ):
        assert BankPdfParser.parse_pdf(b"%PDF-fake") == [{"row_index": 1}]
        ocr_mock.assert_called_once()

    # If the primary Gemini key is stale, fallback to a valid OCR_API_KEY still succeeds
    monkeypatch.setattr(settings, "GEMINI_API_KEY", stale_ocr)
    monkeypatch.setattr(settings, "OCR_API_KEY", security.encrypt_secret("ocr-fallback-key"))
    assert BankPdfParser._resolve_ocr_provider_and_key() == ("gemini", "ocr-fallback-key")

    # If all OCR keys are stale, parse_pdf skips OCR instead of crashing
    monkeypatch.setattr(settings, "OCR_API_KEY", stale_ocr)
    with (
        patch.object(BankPdfParser, "decrypt_pdf_bytes", return_value=b"%PDF-fake"),
        patch("pdfplumber.open", return_value=fake_ctx),
        patch.object(BankPdfParser, "_extract_via_ocr", return_value=[{"row_index": 1}]) as ocr_mock,
    ):
        assert BankPdfParser.parse_pdf(b"%PDF-fake") == []
        ocr_mock.assert_not_called()
