"""Unit tests for SHA-256 audit chain hashing, formatting, and in-memory verification."""

from dataclasses import dataclass
from decimal import Decimal

from app.core.config import settings
from app.models.reconciliation_log import AUDITED_FIELDS, compute_entry_hash, compute_link_hash
from app.services.reconciliation import (
    AuditChainResult,
    build_audit_certificate,
    verify_chain,
)


@dataclass
class MockLog:
    id: str
    batch_id: str
    bank_tx_id: str
    rzp_settlement_id: str | None
    match_status: str
    match_tier: str
    confidence_score: float | None
    delta_amount: Decimal
    diagnostic_type: str
    diagnostic_note: str
    matched_at: str
    human_action: str | None
    created_at: str
    previous_hash: str | None
    entry_hash: str = ""

    def values(self) -> dict:
        return {name: getattr(self, name) for name in AUDITED_FIELDS}


def _seal_mock_log(log: MockLog, prev_hash: str | None) -> str:
    log.previous_hash = prev_hash
    log.entry_hash = compute_entry_hash(log.values(), prev_hash)
    return compute_link_hash(log.values(), prev_hash)


def test_entry_hash_is_deterministic():
    values = {
        "id": "log-1",
        "batch_id": "b-1",
        "bank_tx_id": "tx-1",
        "rzp_settlement_id": "s-1",
        "match_status": "MATCHED",
        "match_tier": "TIER_1",
        "confidence_score": 1.0,
        "delta_amount": Decimal("0.00"),
        "diagnostic_type": "EXACT_MATCH",
        "diagnostic_note": "note",
        "matched_at": "2026-11-20 10:00:00.000000+00:00",
        "human_action": None,
        "created_at": "2026-11-20 10:00:00.000000+00:00",
    }
    h1 = compute_entry_hash(values, None)
    h2 = compute_entry_hash(values, None)
    assert h1 == h2
    assert len(h1) == 64

    # Different previous hash gives different entry hash
    h_other = compute_entry_hash(values, "a" * 64)
    assert h1 != h_other


def test_verify_chain_empty_returns_empty_status():
    result = verify_chain([])
    assert isinstance(result, AuditChainResult)
    assert result.status == "EMPTY"
    assert result.tampered is False
    assert result.total_records == 0
    assert result.verified_records == 0
    assert result.chain_head is None


def test_verify_chain_valid_in_memory():
    logs = []
    prev_link = None
    for i in range(3):
        log = MockLog(
            id=f"log-{i}",
            batch_id="batch-mem",
            bank_tx_id=f"tx-{i}",
            rzp_settlement_id=f"s-{i}",
            match_status="MATCHED",
            match_tier="TIER_1",
            confidence_score=1.0,
            delta_amount=Decimal("0.00"),
            diagnostic_type="EXACT_MATCH",
            diagnostic_note="ok",
            matched_at=f"2026-11-20 10:0{i}:00.000000+00:00",
            human_action=None,
            created_at=f"2026-11-20 10:0{i}:00.000000+00:00",
            previous_hash=None,
        )
        prev_link = _seal_mock_log(log, prev_link)
        logs.append(log)

    result = verify_chain(logs)
    assert result.status == "VERIFIED"
    assert result.tampered is False
    assert result.total_records == 3
    assert result.verified_records == 3
    assert result.chain_head == prev_link


def test_verify_chain_tampered_entry_in_memory():
    logs = []
    prev_link = None
    for i in range(3):
        log = MockLog(
            id=f"log-{i}",
            batch_id="batch-mem",
            bank_tx_id=f"tx-{i}",
            rzp_settlement_id=f"s-{i}",
            match_status="MATCHED",
            match_tier="TIER_1",
            confidence_score=1.0,
            delta_amount=Decimal("0.00"),
            diagnostic_type="EXACT_MATCH",
            diagnostic_note="ok",
            matched_at=f"2026-11-20 10:0{i}:00.000000+00:00",
            human_action=None,
            created_at=f"2026-11-20 10:0{i}:00.000000+00:00",
            previous_hash=None,
        )
        prev_link = _seal_mock_log(log, prev_link)
        logs.append(log)

    # Tamper with delta_amount in log-1
    logs[1].delta_amount = Decimal("999.99")

    result = verify_chain(logs)
    assert result.status == "COMPROMISED"
    assert result.tampered is True
    assert result.failed_at_id == "log-1"
    assert result.reason == "ENTRY_HASH_MISMATCH"
    assert result.verified_records == 1
    assert result.total_records == 3


def test_verify_chain_broken_link_in_memory():
    logs = []
    prev_link = None
    for i in range(3):
        log = MockLog(
            id=f"log-{i}",
            batch_id="batch-mem",
            bank_tx_id=f"tx-{i}",
            rzp_settlement_id=f"s-{i}",
            match_status="MATCHED",
            match_tier="TIER_1",
            confidence_score=1.0,
            delta_amount=Decimal("0.00"),
            diagnostic_type="EXACT_MATCH",
            diagnostic_note="ok",
            matched_at=f"2026-11-20 10:0{i}:00.000000+00:00",
            human_action=None,
            created_at=f"2026-11-20 10:0{i}:00.000000+00:00",
            previous_hash=None,
        )
        prev_link = _seal_mock_log(log, prev_link)
        logs.append(log)

    # Delete middle row
    del logs[1]

    result = verify_chain(logs)
    assert result.status == "COMPROMISED"
    assert result.tampered is True
    assert result.failed_at_id == "log-2"
    assert result.reason == "BROKEN_CHAIN_LINK"


def test_certificate_without_key_is_unsigned(monkeypatch):
    monkeypatch.setattr(settings, "AUDIT_SIGNING_KEY", "")
    res = AuditChainResult(status="VERIFIED", tampered=False, total_records=5, verified_records=5)
    cert = build_audit_certificate("batch-1", res, "")
    assert cert["signed"] is False
    assert cert["signature"] is None
    assert len(cert["content_sha256"]) == 64
    assert cert["verification"]["status"] == "VERIFIED"
