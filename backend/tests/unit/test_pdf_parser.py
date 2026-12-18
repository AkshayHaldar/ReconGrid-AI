"""Unit tests for BankPdfParser and PDF Ingestion."""

import io
from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace

import pypdf
import pytest

from app.utils import pdf_parser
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


HEADER = ["Date", "Narration", "Ref No", "Withdrawal", "Deposit"]


def _page(*tables):
    return SimpleNamespace(extract_tables=lambda: [list(t) for t in tables], extract_text=lambda: "")


class _FakeOpen:
    def __init__(self, pages):
        self.pdf = SimpleNamespace(pages=pages)

    def __enter__(self):
        return self.pdf

    def __exit__(self, *exc):
        return False


def test_headerless_continuation_pages_reuse_first_page_header(monkeypatch):
    pages = [
        _page([HEADER, ["15-Aug-2026", "NEFT CMS000000000001", "", "", "100.00"]]),
        _page([["16-Aug-2026", "NEFT CMS000000000002", "", "40.50", ""], ["17/Aug/26", "IMPS PAY", "", "", "7.25"]]),
        _page([["18-Aug-2026", "NEFT CMS000000000004", "", "", "9.00"]]),
    ]
    monkeypatch.setattr(pdf_parser.pdfplumber, "open", lambda _stream: _FakeOpen(pages))

    rows = BankPdfParser.parse_pdf(create_mock_pdf("x"))

    assert [(r["date"].day, r["amount"], r["direction"], r["raw_csv_row"]["page"]) for r in rows] == [
        (15, Decimal("100.00"), "CREDIT", 1),
        (16, Decimal("40.50"), "DEBIT", 2),
        (17, Decimal("7.25"), "CREDIT", 2),
        (18, Decimal("9.00"), "CREDIT", 3),
    ]
    assert rows[1]["utr"] == "CMS000000000002"
    assert rows[0]["date"] == datetime(2026, 8, 15, tzinfo=UTC)


def test_new_header_on_later_page_replaces_carried_header(monkeypatch):
    swapped = ["Date", "Narration", "Ref No", "Deposit", "Withdrawal"]
    pages = [
        _page([HEADER, ["15-Aug-2026", "first", "", "", "100.00"]]),
        _page([swapped, ["16-Aug-2026", "second", "", "5.00", ""]]),
        _page([["17-Aug-2026", "third", "", "6.00", ""]]),
    ]
    monkeypatch.setattr(pdf_parser.pdfplumber, "open", lambda _stream: _FakeOpen(pages))

    rows = BankPdfParser.parse_pdf(create_mock_pdf("x"))

    assert [(r["amount"], r["direction"]) for r in rows] == [
        (Decimal("100.00"), "CREDIT"),
        (Decimal("5.00"), "CREDIT"),
        (Decimal("6.00"), "CREDIT"),
    ]


def test_headerless_table_with_other_shape_is_not_parsed(monkeypatch):
    pages = [
        _page([HEADER, ["15-Aug-2026", "first", "", "", "100.00"]]),
        _page([["16-Aug-2026", "summary", "999.00"]]),
    ]
    monkeypatch.setattr(pdf_parser.pdfplumber, "open", lambda _stream: _FakeOpen(pages))

    rows = BankPdfParser.parse_pdf(create_mock_pdf("x"))

    assert len(rows) == 1


def test_headerless_table_without_any_header_yet_is_skipped():
    page = _page([["15-Aug-2026", "orphan", "", "", "100.00"]])

    assert BankPdfParser._extract_tables_from_page(page, 1) == []


def test_wrapped_narration_merges_into_previous_transaction():
    page = _page(
        [
            HEADER,
            ["15-Aug-2026", "NEFT FROM ACME TRADERS PRIVATE", "", "", "100.00"],
            ["", "LIMITED CMS000000000009", "", "", ""],
            ["16-Aug-2026", "IMPS", "", "5.00", ""],
        ]
    )
    unwrapped = _page(
        [HEADER, ["15-Aug-2026", "NEFT FROM ACME TRADERS PRIVATE LIMITED CMS000000000009", "", "", "100.00"]]
    )

    rows = BankPdfParser._extract_tables_from_page(page, 1)
    (reference,) = BankPdfParser._extract_tables_from_page(unwrapped, 1)

    assert len(rows) == 2
    assert rows[0]["description"] == "NEFT FROM ACME TRADERS PRIVATE LIMITED CMS000000000009"
    assert rows[0]["utr"] == "CMS000000000009"
    assert rows[0]["row_hash"] == reference["row_hash"]
    assert rows[1]["description"] == "IMPS"


def test_wrapped_utr_in_ref_column_is_merged_before_hashing():
    page = _page([HEADER, ["15-Aug-2026", "NEFT", "CMS0000", "", "100.00"], ["", "", "00000010", "", ""]])

    (row,) = BankPdfParser._extract_tables_from_page(page, 1)

    assert row["utr"] == "CMS000000000010"


def test_continuation_row_without_previous_transaction_is_ignored():
    page = _page([HEADER, ["", "dangling text", "", "", ""], ["15-Aug-2026", "NEFT", "", "", "1.00"]])

    rows = BankPdfParser._extract_tables_from_page(page, 1)

    assert [r["description"] for r in rows] == ["NEFT"]


def test_row_with_amount_but_no_date_is_not_merged():
    page = _page([HEADER, ["15-Aug-2026", "NEFT", "", "", "1.00"], ["", "orphan amount", "", "", "50.00"]])

    rows = BankPdfParser._extract_tables_from_page(page, 1)

    assert len(rows) == 1
    assert rows[0]["description"] == "NEFT"
    assert rows[0]["amount"] == Decimal("1.00")


def test_wrapped_narration_at_top_of_next_page_merges_into_last_transaction_of_previous_page(monkeypatch):
    pages = [
        _page([HEADER, ["15-Aug-2026", "NEFT FROM ACME", "", "", "100.00"]]),
        _page([["", "TRADERS CMS000000000011", "", "", ""], ["16-Aug-2026", "IMPS", "", "5.00", ""]]),
    ]
    monkeypatch.setattr(pdf_parser.pdfplumber, "open", lambda _stream: _FakeOpen(pages))

    rows = BankPdfParser.parse_pdf(create_mock_pdf("x"))

    assert [r["description"] for r in rows] == ["NEFT FROM ACME TRADERS CMS000000000011", "IMPS"]
    assert rows[0]["utr"] == "CMS000000000011"
