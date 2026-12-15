"""PDF statements number identical rows over the whole file and read the running balance column."""

from decimal import Decimal
from types import SimpleNamespace

import pdfplumber
import pytest

from app.utils.balance_check import check_statement_balance, find_balance_column, parse_balance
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


def test_text_line_rows_carry_no_balance_so_the_check_is_skipped(monkeypatch):
    # Without a header the last number of a line cannot be told apart from an amount, so the
    # fallback parser does not guess a balance and the check reports nothing for these PDFs.
    text = "24/08/2026 NEFT SALARY 10,000.00 1,10,000.00\n25/08/2026 BANK CHARGES 177.00 1,09,823.00\n"
    page = SimpleNamespace(extract_tables=lambda: [], extract_text=lambda: text)

    rows = _parse(monkeypatch, page)

    assert len(rows) == 2
    assert all(r.get("balance") is None for r in rows)
    assert check_statement_balance(rows) is None


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("1,000.00 Dr.", Decimal("-1000.00")),
        ("1,000.00 Cr.", Decimal("1000.00")),
        ("1,000.00DR.", Decimal("-1000.00")),
        ("1,000.00 Dr", Decimal("-1000.00")),
        ("(1,000.00)", Decimal("-1000.00")),
        ("1,000.00", Decimal("1000.00")),
        ("N/A", None),
        ("12.34.56", None),
    ],
)
def test_parse_balance_reads_dr_and_cr_with_a_full_stop(raw, expected):
    assert parse_balance(raw) == expected


def test_table_balances_with_a_full_stop_are_still_checked(monkeypatch):
    page = _page(
        ["24/08/2026", "CHEQUE", "500.00", "", "400.00 Dr."],
        ["25/08/2026", "NEFT", "", "1000.00", "600.00 Cr."],
    )

    check = check_statement_balance(_parse(monkeypatch, page))

    assert check is not None and check.is_balanced
    assert (check.opening_balance, check.closing_balance) == (Decimal("100.00"), Decimal("600.00"))


def test_balance_column_is_found_only_when_unambiguous():
    assert find_balance_column(HEADER) == 4
    assert find_balance_column(["Date", "Opening Balance", "Closing_Balance"]) == 2
    assert find_balance_column(["Date", "Available Balance", "Closing Balance (INR)"]) == 2
    assert find_balance_column(["Date", "Balance (INR)", "Amount"]) == 1
    assert find_balance_column(["Date", "Available Balance", "Ledger Balance"]) is None
    assert find_balance_column(["Date", "Narration", "Amount"]) is None
