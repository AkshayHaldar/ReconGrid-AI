"""Running balance parsing and the opening + credits - debits = closing check for bank statements."""

import re
from collections.abc import Sequence
from decimal import Decimal
from typing import Any

from app.schemas.bank import StatementBalanceCheck
from app.utils.money import parse_amount_and_direction

BALANCE_HEADER = re.compile(r"\b(balance|bal)\b", re.IGNORECASE)
NO_BALANCE_VALUES = {"", "-", "--", "---", "NA", "N/A", "NIL", "NONE", "."}


def find_balance_column(headers: Sequence[str]) -> int | None:
    """Index of the running balance column, or None when there is none or more than one could be it."""
    cleaned = [" ".join(h.replace("_", " ").split()).lower() for h in headers]
    candidates = [i for i, h in enumerate(cleaned) if BALANCE_HEADER.search(h) and "opening" not in h]
    if len(candidates) > 1:
        candidates = [i for i in candidates if cleaned[i].startswith(("closing", "running"))]
    return candidates[0] if len(candidates) == 1 else None


def parse_balance(raw: str) -> Decimal | None:
    """Signed balance (Dr, minus or parentheses mean overdrawn). Unreadable cells give None, never an error."""
    # "1,000.00 Dr." is read like "1,000.00 Dr"; the amount parser does not take the full stop.
    text = re.sub(r"(DR|CR)\.$", r"\1", raw.strip().upper())
    if text in NO_BALANCE_VALUES or not any(c.isdigit() for c in text):
        return None
    try:
        amount, direction = parse_amount_and_direction(text)
    except (ValueError, ArithmeticError):
        return None
    return -amount if direction == "DEBIT" else amount


def _signed_amount(row: dict[str, Any]) -> Decimal:
    return row["amount"] if row["direction"] == "CREDIT" else -row["amount"]


def _count_links(rows: Sequence[dict[str, Any]]) -> int:
    """How many neighbouring rows satisfy "previous balance + this amount = this balance"."""
    return sum(
        1
        for previous, row in zip(rows, rows[1:])
        if previous.get("balance") is not None
        and row.get("balance") is not None
        and previous["balance"] + _signed_amount(row) == row["balance"]
    )


def check_statement_balance(parsed_rows: Sequence[dict[str, Any]]) -> StatementBalanceCheck | None:
    """Checks one statement's rows. The opening balance is the one before the oldest transaction.

    Needs a balance on the first and last transaction and at least two transactions (one row always
    agrees with itself). Statements listed newest first are recognised by their running balances,
    or by their dates when the balances do not settle it.
    """
    rows = [r for r in parsed_rows if "validation_error" not in r]
    if len(rows) < 2 or rows[0].get("balance") is None or rows[-1].get("balance") is None:
        return None

    reversed_rows = rows[::-1]
    forward, backward = _count_links(rows), _count_links(reversed_rows)
    if backward > forward or (backward == forward and rows[0]["date"] > rows[-1]["date"]):
        rows = reversed_rows

    zero = Decimal("0.00")
    credits = sum((r["amount"] for r in rows if r["direction"] == "CREDIT"), zero)
    debits = sum((r["amount"] for r in rows if r["direction"] != "CREDIT"), zero)
    opening = rows[0]["balance"] - _signed_amount(rows[0])
    closing = rows[-1]["balance"]
    expected = opening + credits - debits
    return StatementBalanceCheck(
        is_balanced=closing == expected,
        opening_balance=opening,
        total_credits=credits,
        total_debits=debits,
        expected_closing_balance=expected,
        closing_balance=closing,
        difference=closing - expected,
    )
