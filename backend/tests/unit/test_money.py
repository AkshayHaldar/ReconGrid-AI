"""Unit tests for strict Decimal financial utilities."""

from decimal import Decimal

import pytest

from app.utils.money import (
    UnscaledPaiseAmountError,
    format_inr,
    is_amount_matching,
    paise_to_rupees,
    parse_amount_and_direction,
    rupees_to_paise,
    to_decimal,
    validate_raw_amount_format,
)


def test_to_decimal_precision():
    assert to_decimal("12450.50") == Decimal("12450.50")
    assert to_decimal(100) == Decimal("100.00")
    assert to_decimal(None) == Decimal("0.00")
    assert to_decimal("1,42,85,900.00") == Decimal("14285900.00")
    assert to_decimal("1,23,456.78") == Decimal("123456.78")
    assert to_decimal("12,34,56,789.50") == Decimal("123456789.50")
    assert to_decimal("₹ 1,23,456.78") == Decimal("123456.78")
    assert to_decimal("(1,23,456.78)") == Decimal("-123456.78")


def test_paise_conversions():
    # 500000 paise = 5,000.00 INR
    assert paise_to_rupees(500000) == Decimal("5000.00")
    assert rupees_to_paise(Decimal("5000.00")) == 500000
    assert paise_to_rupees(9820050) == Decimal("98200.50")
    assert rupees_to_paise("98200.50") == 9820050


def test_amount_matching_tolerance():
    amt1 = Decimal("1000.00")
    amt2 = Decimal("1000.50")
    amt3 = Decimal("1002.00")

    assert is_amount_matching(amt1, amt2, tolerance=Decimal("1.00")) is True
    assert is_amount_matching(amt1, amt3, tolerance=Decimal("1.00")) is False


def test_format_inr():
    assert format_inr(Decimal("14285900.00")) == "₹ 1,42,85,900.00"
    assert format_inr(Decimal("98200.00")) == "₹ 98,200.00"
    assert format_inr(Decimal("-15000.00")) == "(₹ 15,000.00)"


@pytest.mark.parametrize(
    "raw",
    [
        "₹ -1,200.00",
        "₹-1,200.00",
        "INR -1,200.00",
        "inr -1,200.00",
        "Rs. -1,200.00",
        "RS -1,200.00",
        "- ₹1,200.00",
        "-1,200.00",
        "\u20b9\u00a0-1,200.00",
        "1,200.00 Dr.",
        "1,200.00Dr.",
        "1,200.00 DR",
        "₹ 1,200.00 Dr.",
        "Dr. 1,200.00",
        "DR 1,200.00",
        "(1,200.00)",
        "₹ (1,200.00)",
    ],
)
def test_debit_amounts_keep_their_direction(raw):
    assert parse_amount_and_direction(raw) == (Decimal("1200.00"), "DEBIT")


@pytest.mark.parametrize(
    "raw",
    [
        "1,200.00",
        "₹ 1,200.00",
        "INR 1,200.00",
        "Rs. 1,200.00",
        "RS. 1200",
        "1,200.00 Cr",
        "1,200.00 Cr.",
        "Cr. 1,200.00",
    ],
)
def test_credit_amounts_stay_credit(raw):
    assert parse_amount_and_direction(raw) == (Decimal("1200.00"), "CREDIT")


def test_marker_full_stop_is_not_read_as_a_decimal_point():
    assert to_decimal("Dr. 500") == Decimal("500.00")
    assert to_decimal("Cr.500") == Decimal("500.00")


@pytest.mark.parametrize("raw", ["100000 Dr.", "- ₹100000", "INR -500000"])
def test_unscaled_paise_check_sees_through_markers(raw):
    with pytest.raises(UnscaledPaiseAmountError):
        validate_raw_amount_format(raw)
