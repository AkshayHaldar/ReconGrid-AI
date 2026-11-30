"""PDF statements number identical rows over the whole file and read the running balance column."""

from decimal import Decimal
from types import SimpleNamespace

import pdfplumber

from app.utils.balance_check import check_statement_balance, find_balance_column
from app.utils.pdf_parser import BankPdfParser

HEADER = ["Date", "Narration", "Withdrawal", "Deposit", "Balance"]


def _page(*rows: list[str]):
    return SimpleNamespace(extract_tables=lambda: [[HEADER, *rows]], extract_text=lambda: "")


def _parse(monkeypatch, *pages) -> list[dict]:
    class FakePdf:
        def __init__(self):
            self.pages = list(pages)

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    monkeypatch.setattr(BankPdfParser, "decrypt_pdf_bytes", classmethod(lambda cls, data, password=None: data))
    monkeypatch.setattr(pdfplumber, "open", lambda _: FakePdf())
    return BankPdfParser.parse_pdf(b"%PDF")


def test_identical_table_rows_across_pages_get_distinct_stable_hashes(monkeypatch):
    first_page = _page(
        ["24/08/2026", "BANK CHARGES", "177.00", "", "823.00"],
        ["24/08/2026", "BANK CHARGES", "177.00", "", "646.00"],
    )
    second_page = _page(["24/08/2026", "BANK CHARGES", "177.00", "", "469.00"])

    rows = _parse(monkeypatch, first_page, second_page)

    assert len({r["row_hash"] for r in rows}) == 3
    assert [r["row_hash"] for r in _parse(monkeypatch, first_page, second_page)] == [r["row_hash"] for r in rows]
    # Splitting the same rows over different pages does not change their identity.
    one_page = _page(*first_page.extract_tables()[0][1:], *second_page.extract_tables()[0][1:])
    assert [r["row_hash"] for r in _parse(monkeypatch, one_page)] == [r["row_hash"] for r in rows]
    check = check_statement_balance(rows)
    assert check is not None and check.is_balanced
    assert (check.opening_balance, check.closing_balance) == (Decimal("1000.00"), Decimal("469.00"))


def test_identical_text_lines_get_distinct_hashes(monkeypatch):
    text = "24/08/2026 BANK CHARGES 177.00 DR\n24/08/2026 BANK CHARGES 177.00 DR\n"
    page = SimpleNamespace(extract_tables=lambda: [], extract_text=lambda: text)

    rows = _parse(monkeypatch, page)

    assert [r["amount"] for r in rows] == [Decimal("177.00")] * 2
    assert len({r["row_hash"] for r in rows}) == 2
    assert check_statement_balance(rows) is None


def test_balance_column_is_found_only_when_unambiguous():
    assert find_balance_column(HEADER) == 4
    assert find_balance_column(["Date", "Opening Balance", "Closing_Balance"]) == 2
    assert find_balance_column(["Date", "Available Balance", "Closing Balance (INR)"]) == 2
    assert find_balance_column(["Date", "Balance (INR)", "Amount"]) == 1
    assert find_balance_column(["Date", "Available Balance", "Ledger Balance"]) is None
    assert find_balance_column(["Date", "Narration", "Amount"]) is None
