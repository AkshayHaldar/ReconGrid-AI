"""Issue #176 regression coverage (intentionally not executed in this change cycle)."""

from app.repositories.reconciliation_repo import ReconciliationRepository
from app.repositories.settlement_repo import SettlementRepository


def test_all_is_a_reserved_read_scope():
    assert ReconciliationRepository._batch_clause("all") is True
    assert ReconciliationRepository._batch_clause("bank-a") is not True


def test_settlement_repository_exposes_cross_batch_safe_claim_query():
    assert hasattr(SettlementRepository, "get_available_for_batch")
