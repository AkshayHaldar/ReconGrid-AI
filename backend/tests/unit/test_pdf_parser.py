"""Unit tests for BankPdfParser and PDF Ingestion."""

import io
from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace

import httpx
import pypdf
import pytest

from app.core.config import settings
from app.utils.pdf_parser import (
    BANK_PASSWORD_FORMATS,
    BankPdfParser,
    PdfInvalidPasswordError,
    PdfPasswordRequiredError,
)


def create_mock_pdf(text_content: str, password: str | None = None) -> bytes:
    """Helper to create a simple mock PDF in-memory with optional encryption."""
    # Create a basic valid PDF using pypdf
    writer = pypdf.PdfWriter()
    page = writer.add_blank_page(width=612, height=792)

    if password:
        writer.encrypt(user_password=password, owner_password=password + "_owner")

    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def test_bank_password_formats_catalog():
    assert len(BANK_PASSWORD_FORMATS) >= 5
    banks = [b["bank"] for b in BANK_PASSWORD_FORMATS]
    assert "HDFC Bank" in banks
    assert "ICICI Bank" in banks
    assert "State Bank of India (SBI)" in banks
    assert "Axis Bank" in banks


def test_pdf_password_required_on_encrypted():
    encrypted_pdf = create_mock_pdf("Sample text", password="mypassword123")
    with pytest.raises(PdfPasswordRequiredError):
        BankPdfParser.decrypt_pdf_bytes(encrypted_pdf, password=None)

    with pytest.raises(PdfPasswordRequiredError):
        BankPdfParser.decrypt_pdf_bytes(encrypted_pdf, password="")


def test_pdf_invalid_password():
    encrypted_pdf = create_mock_pdf("Sample text", password="correct_password")
    with pytest.raises(PdfInvalidPasswordError):
        BankPdfParser.decrypt_pdf_bytes(encrypted_pdf, password="wrong_password")


def test_pdf_successful_decryption():
    encrypted_pdf = create_mock_pdf("Sample text", password="correct_password")
    decrypted = BankPdfParser.decrypt_pdf_bytes(encrypted_pdf, password="correct_password")
    assert isinstance(decrypted, bytes)
    assert len(decrypted) > 0
    reader = pypdf.PdfReader(io.BytesIO(decrypted))
    assert not reader.is_encrypted


# --- Multi-page tables, wrapped narrations, DD-Mon-YYYY dates and mocked OCR -------------------------------------

HEADER = ["Date", "Narration", "Chq/Ref No", "Withdrawal", "Deposit", "Balance"]


def _page(*tables):
    return SimpleNamespace(extract_tables=lambda: list(tables))


def _assert_exact_amounts(rows):
    for row in rows:
        assert isinstance(row["amount"], Decimal)
        assert row["date"].tzinfo is UTC


@pytest.fixture
def two_page_pdf(monkeypatch):
    """Patch pdfplumber.open so parse_pdf walks two synthetic pages (no real PDF content needed)."""

    def install(pages):
        class _Pdf:
            def __init__(self):
                self.pages = pages

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

        monkeypatch.setattr("app.utils.pdf_parser.pdfplumber.open", lambda _stream: _Pdf())

    return install


def test_headerless_continuation_page_reuses_previous_header(two_page_pdf):
    page1 = _page(
        [
            HEADER,
            ["15-Aug-2026", "UPI/123456789012/shop", "", "100.00", "", "900.00"],
            ["16-Aug-2026", "NEFT CMS002938491801", "", "", "250.50", "1150.50"],
        ]
    )
    # Page 2 carries only data rows: the bank prints the header once.
    page2 = _page(
        [
            ["17-Aug-2026", "IMPS 987654321098 refund", "", "", "75.25", "1225.75"],
            ["18-Aug-2026", "ATM WDL 000111222333", "", "300.00", "", "925.75"],
        ]
    )
    two_page_pdf([page1, page2])

    rows = BankPdfParser.parse_pdf(create_mock_pdf("ignored"))

    assert [r["amount"] for r in rows] == [Decimal("100.00"), Decimal("250.50"), Decimal("75.25"), Decimal("300.00")]
    assert [r["direction"] for r in rows] == ["DEBIT", "CREDIT", "CREDIT", "DEBIT"]
    assert [r["raw_csv_row"]["page"] for r in rows] == [1, 1, 2, 2]
    assert rows[2]["utr"] == "987654321098"
    _assert_exact_amounts(rows)


def test_repeated_header_on_page_two_is_not_parsed_as_a_transaction():
    state: dict = {}
    BankPdfParser._extract_tables_from_page(
        _page([HEADER, ["15-Aug-2026", "x CMS002938491801", "", "", "10.00", "10.00"]]), 1, state
    )

    rows = BankPdfParser._extract_tables_from_page(
        _page([HEADER, ["16-Aug-2026", "y CMS002938491802", "", "20.00", "", "0.00"]]), 2, state
    )

    assert len(rows) == 1
    assert rows[0]["amount"] == Decimal("20.00")
    assert rows[0]["direction"] == "DEBIT"


def test_headerless_table_without_any_earlier_header_is_skipped():
    page = _page(
        [
            ["15-Aug-2026", "UPI/123456789012", "", "100.00", "", "900.00"],
            ["16-Aug-2026", "x", "", "", "5.00", "905.00"],
        ]
    )

    assert BankPdfParser._extract_tables_from_page(page, 1) == []
    assert BankPdfParser._extract_tables_from_page(page, 1, {}) == []


def test_single_row_continuation_table_is_kept():
    state: dict = {}
    BankPdfParser._extract_tables_from_page(
        _page([HEADER, ["15-Aug-2026", "a CMS002938491801", "", "", "10.00", "10.00"]]), 1, state
    )

    rows = BankPdfParser._extract_tables_from_page(
        _page([["16-Aug-2026", "b CMS002938491802", "", "", "5.00", "15.00"]]), 2, state
    )

    assert [r["amount"] for r in rows] == [Decimal("5.00")]


def test_unscaled_paise_on_continuation_page_is_flagged_not_imported():
    state: dict = {}
    BankPdfParser._extract_tables_from_page(
        _page([HEADER, ["15-Aug-2026", "a CMS002938491801", "", "", "10.00", "10.00"]]), 1, state
    )

    rows = BankPdfParser._extract_tables_from_page(
        _page([["16-Aug-2026", "b CMS002938491802", "", "", "1234567", "99.00"]]), 2, state
    )

    assert len(rows) == 1
    assert "validation_error" in rows[0]
    assert rows[0]["validation_error"].startswith("Page 2")


def test_wrapped_multiline_narration_is_joined_and_utr_is_found():
    page = _page(
        [
            HEADER,
            [
                "15-Aug-2026",
                "NEFT-HDFC\nCMS002938491801\nACME TRADERS PVT",
                "",
                "",
                "1,25,000.75",
                "1,30,000.75",
            ],
        ]
    )

    rows = BankPdfParser._extract_tables_from_page(page, 1)

    assert len(rows) == 1
    assert rows[0]["description"] == "NEFT-HDFC CMS002938491801 ACME TRADERS PVT"
    assert "\n" not in rows[0]["description"]
    assert rows[0]["utr"] == "CMS002938491801"
    assert rows[0]["amount"] == Decimal("125000.75")
    assert rows[0]["direction"] == "CREDIT"


def test_explicit_reference_column_wins_over_utr_in_narration():
    page = _page([HEADER, ["15-Aug-2026", "NEFT CMS002938491801", "REF99887766", "40.00", "", "60.00"]])

    rows = BankPdfParser._extract_tables_from_page(page, 1)

    assert rows[0]["utr"] == "REF99887766"


@pytest.mark.parametrize("raw_date", ["15-Aug-2026", "15/Aug/2026", "15-AUG-2026", "15-Aug-26"])
def test_month_name_dates_with_dash_and_slash(raw_date):
    page = _page([HEADER, [raw_date, "UPI/123456789012", "", "10.00", "", "90.00"]])

    rows = BankPdfParser._extract_tables_from_page(page, 1)

    assert len(rows) == 1
    assert rows[0]["date"] == datetime(2026, 8, 15, tzinfo=UTC)


@pytest.mark.parametrize("raw_date", ["15-Aug-2026", "15/Aug/2026"])
def test_month_name_dates_in_text_lines(raw_date):
    rows = BankPdfParser._extract_from_text_lines(f"{raw_date} UPI/123456789012 shop 10.00 DR", 1)

    assert len(rows) == 1
    assert rows[0]["date"] == datetime(2026, 8, 15, tzinfo=UTC)
    assert rows[0]["amount"] == Decimal("10.00")
    assert rows[0]["direction"] == "DEBIT"
    _assert_exact_amounts(rows)


def test_invalid_month_name_date_row_is_skipped_without_dropping_the_next_row():
    page = _page(
        [
            HEADER,
            ["32-Aug-2026", "bad date", "", "10.00", "", "90.00"],
            ["15-Aug-2026", "UPI/123456789012", "", "10.00", "", "80.00"],
        ]
    )

    rows = BankPdfParser._extract_tables_from_page(page, 1)

    assert [r["date"] for r in rows] == [datetime(2026, 8, 15, tzinfo=UTC)]


# --- _extract_via_ocr with a fake HTTP client (no network) ----------------------------------------------------


class _FakeImage:
    def save(self, buf, format):  # noqa: A002 - mirrors PIL.Image.save
        buf.write(b"\x89PNG-synthetic")


class _FakeOcrPage:
    def to_image(self, resolution):
        return SimpleNamespace(original=_FakeImage())


class _FakeResponse:
    def __init__(self, status_code=200, payload=None):
        self.status_code = status_code
        self._payload = payload

    def json(self):
        if isinstance(self._payload, Exception):
            raise self._payload
        return self._payload


def _install_ocr(monkeypatch, provider, responses):
    """Patch settings and httpx.Client; return the list of recorded POST calls."""
    monkeypatch.setattr(settings, "OCR_PROVIDER", provider)
    monkeypatch.setattr(settings, "OCR_API_KEY", "test-key")
    monkeypatch.setattr(settings, "GEMINI_API_KEY", "test-key")
    monkeypatch.setattr(settings, "LLM_API_KEY", "test-key")
    calls: list[dict] = []
    queue = list(responses)

    class _Client:
        def __init__(self, *a, **kw):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def post(self, url, **kw):
            calls.append({"url": url, **kw})
            item = queue.pop(0)
            if isinstance(item, Exception):
                raise item
            return item

    monkeypatch.setattr("app.utils.pdf_parser.httpx.Client", _Client)
    return calls


def _gemini_body(text):
    return {"candidates": [{"content": {"parts": [{"text": text}]}}]}


OCR_JSON = (
    'Here you go: [{"date": "2026-08-15", "description": "NEFT CMS002938491801 ACME", "utr": null, '
    '"amount": 1250.5, "direction": "credit"}, '
    '{"date": "2026-08-16", "description": "UPI shop", "utr": "UTR12345678", "amount": "99.10", "direction": "DEBIT"}]'
)


def test_ocr_gemini_valid_json_is_normalised(monkeypatch):
    calls = _install_ocr(monkeypatch, "gemini", [_FakeResponse(200, _gemini_body(OCR_JSON))])

    rows = BankPdfParser._extract_via_ocr(SimpleNamespace(pages=[_FakeOcrPage()]))

    assert len(calls) == 1
    assert "generativelanguage.googleapis.com" in calls[0]["url"]
    assert calls[0]["headers"]["x-goog-api-key"] == "test-key"
    assert [r["row_index"] for r in rows] == [1, 2]
    assert [r["amount"] for r in rows] == [Decimal("1250.5"), Decimal("99.10")]
    assert [r["direction"] for r in rows] == ["CREDIT", "DEBIT"]
    assert rows[0]["utr"] == "CMS002938491801"
    assert rows[1]["utr"] == "UTR12345678"
    assert rows[0]["date"] == datetime(2026, 8, 15, tzinfo=UTC)
    _assert_exact_amounts(rows)


def test_ocr_row_index_continues_across_pages(monkeypatch):
    _install_ocr(
        monkeypatch,
        "gemini",
        [_FakeResponse(200, _gemini_body(OCR_JSON)), _FakeResponse(200, _gemini_body(OCR_JSON))],
    )

    rows = BankPdfParser._extract_via_ocr(SimpleNamespace(pages=[_FakeOcrPage(), _FakeOcrPage()]))

    assert [r["row_index"] for r in rows] == [1, 2, 3, 4]


def test_ocr_openai_valid_json(monkeypatch):
    body = {"choices": [{"message": {"content": OCR_JSON}}]}
    calls = _install_ocr(monkeypatch, "openai", [_FakeResponse(200, body)])

    rows = BankPdfParser._extract_via_ocr(SimpleNamespace(pages=[_FakeOcrPage()]))

    assert calls[0]["url"].endswith("/chat/completions")
    assert calls[0]["headers"]["Authorization"] == "Bearer test-key"
    assert len(rows) == 2


def test_ocr_space_parsed_text_goes_through_text_line_parser(monkeypatch):
    body = {
        "IsErroredOnProcessing": False,
        "ParsedResults": [{"ParsedText": "24 Aug 2026 CMS002938491801 ACME 100.00 CR"}],
    }
    calls = _install_ocr(monkeypatch, "ocr_space", [_FakeResponse(200, body)])

    rows = BankPdfParser._extract_via_ocr(SimpleNamespace(pages=[_FakeOcrPage()]))

    assert calls[0]["url"] == "https://api.ocr.space/parse/image"
    assert len(rows) == 1
    assert rows[0]["amount"] == Decimal("100.00")
    assert rows[0]["direction"] == "CREDIT"
    assert rows[0]["raw_csv_row"]["page"] == 1


@pytest.mark.parametrize(
    "text",
    [
        "I could not read this page.",  # no JSON array at all
        '[{"date": "2026-08-15", "description": "x", "amount": 1.0,}]',  # trailing comma: invalid JSON
        '[{"date": "not a date", "description": "x", "amount": 1, "direction": "CREDIT"}]',  # bad date
    ],
)
def test_ocr_malformed_llm_output_falls_back_to_no_rows(monkeypatch, text):
    _install_ocr(monkeypatch, "gemini", [_FakeResponse(200, _gemini_body(text))])

    assert BankPdfParser._extract_via_ocr(SimpleNamespace(pages=[_FakeOcrPage()])) == []


def test_ocr_unexpected_response_shape_is_skipped(monkeypatch):
    _install_ocr(monkeypatch, "gemini", [_FakeResponse(200, {"candidates": []})])

    assert BankPdfParser._extract_via_ocr(SimpleNamespace(pages=[_FakeOcrPage()])) == []


@pytest.mark.parametrize("provider", ["gemini", "openai", "ocr_space"])
@pytest.mark.parametrize("status", [400, 401, 429, 500, 503])
def test_ocr_non_200_returns_no_rows(monkeypatch, provider, status):
    _install_ocr(monkeypatch, provider, [_FakeResponse(status, {"error": "boom"})])

    assert BankPdfParser._extract_via_ocr(SimpleNamespace(pages=[_FakeOcrPage()])) == []


def test_ocr_space_processing_error_returns_no_rows(monkeypatch):
    body = {"IsErroredOnProcessing": True, "ErrorMessage": ["bad image"]}
    _install_ocr(monkeypatch, "ocr_space", [_FakeResponse(200, body)])

    assert BankPdfParser._extract_via_ocr(SimpleNamespace(pages=[_FakeOcrPage()])) == []


def test_ocr_one_failing_page_does_not_lose_the_others(monkeypatch):
    _install_ocr(
        monkeypatch,
        "gemini",
        [
            _FakeResponse(503, {}),
            httpx.ConnectError("offline"),
            _FakeResponse(200, _gemini_body(OCR_JSON)),
        ],
    )

    rows = BankPdfParser._extract_via_ocr(SimpleNamespace(pages=[_FakeOcrPage(), _FakeOcrPage(), _FakeOcrPage()]))

    assert [r["row_index"] for r in rows] == [1, 2]


def test_ocr_invalid_json_body_does_not_raise(monkeypatch):
    _install_ocr(monkeypatch, "gemini", [_FakeResponse(200, ValueError("not json"))])

    assert BankPdfParser._extract_via_ocr(SimpleNamespace(pages=[_FakeOcrPage()])) == []


def test_ocr_unsupported_provider_is_rejected(monkeypatch):
    _install_ocr(monkeypatch, "textract", [])

    with pytest.raises(ValueError, match="Unsupported OCR_PROVIDER"):
        BankPdfParser._extract_via_ocr(SimpleNamespace(pages=[_FakeOcrPage()]))


def test_ocr_without_api_key_makes_no_request(monkeypatch):
    calls = _install_ocr(monkeypatch, "gemini", [])
    monkeypatch.setattr(settings, "OCR_API_KEY", "")
    monkeypatch.setattr(settings, "GEMINI_API_KEY", "")
    monkeypatch.setattr(settings, "LLM_API_KEY", "")

    assert BankPdfParser._extract_via_ocr(SimpleNamespace(pages=[_FakeOcrPage()])) == []
    assert calls == []


def test_parse_pdf_falls_back_to_ocr_for_scanned_pages(monkeypatch, two_page_pdf):
    calls = _install_ocr(monkeypatch, "gemini", [_FakeResponse(200, _gemini_body(OCR_JSON))])
    scanned = SimpleNamespace(extract_tables=lambda: [], extract_text=lambda: "", to_image=_FakeOcrPage().to_image)
    two_page_pdf([scanned])

    rows = BankPdfParser.parse_pdf(create_mock_pdf("ignored"))

    assert len(calls) == 1
    assert len(rows) == 2
