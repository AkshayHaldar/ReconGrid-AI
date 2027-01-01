"""Unit tests for fuzzy descriptor matching."""

import difflib

import Levenshtein

from app.utils import fuzzy
from app.utils.fuzzy import compute_string_similarity, is_fuzzy_match, normalize_descriptor


def test_normalize_descriptor():
    raw = "RTGS/CMS002938491801/HDFC/RAZORPAY SOFTWARE PVT"
    norm = normalize_descriptor(raw)
    assert "RAZORPAY" in norm
    assert "SOFTWARE" in norm
    assert "/" not in norm


def test_fuzzy_match_threshold():
    str1 = "RTGS RAZORPAY SOFTWARE PRIVATE LIMITED BANGALORE"
    str2 = "RTGS RAZORPAY SOFTWARE PRIVATE LIMITED BANGLORE 94"

    matched, score = is_fuzzy_match(str1, str2, threshold=0.90)
    assert matched is True
    assert score >= 0.90


def test_fuzzy_mismatch():
    str1 = "CMS HDFC SALARY TRANSFER"
    str2 = "RAZORPAY PAYMENT GATEWAY PAYOUT"

    matched, score = is_fuzzy_match(str1, str2, threshold=0.90)
    assert matched is False
    assert score < 0.50


def test_similarity_uses_levenshtein_ratio():
    str1 = "RAZORPAY SOFTWARE PRIVATE LIMITED"
    str2 = "RAZORPAY SOFTWARE PVT LIMITED 94"

    expected = round(Levenshtein.ratio(normalize_descriptor(str1), normalize_descriptor(str2)), 4)
    assert compute_string_similarity(str1, str2) == expected
    assert 0.0 < expected < 1.0


def test_similarity_falls_back_to_difflib_without_levenshtein(monkeypatch):
    str1 = "RAZORPAY SOFTWARE PRIVATE LIMITED"
    str2 = "RAZORPAY SOFTWARE PVT LIMITED 94"
    monkeypatch.setattr(fuzzy, "_levenshtein_ratio", None)

    expected = round(difflib.SequenceMatcher(None, normalize_descriptor(str1), normalize_descriptor(str2)).ratio(), 4)
    assert compute_string_similarity(str1, str2) == expected


def test_similarity_edges_are_unchanged():
    assert compute_string_similarity("SAME TEXT", "same  text") == 1.0
    assert compute_string_similarity("", "ABC") == 0.0
    assert compute_string_similarity(None, None) == 0.0
    # Every token is filtered out, so the raw strings are compared instead.
    assert compute_string_similarity("NEFT", "NEFT") == 1.0
    assert compute_string_similarity("NEFT", "RTGS") == round(Levenshtein.ratio("NEFT", "RTGS"), 4)
