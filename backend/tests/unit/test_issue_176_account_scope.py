"""Behavioral unit coverage for Issue #176 account and consolidated scopes."""

from app.models.bank_transaction import BankTransaction
from app.repositories.reconciliation_repo import ReconciliationRepository


def test_account_scope_is_a_bank_transaction_predicate():
    predicate = ReconciliationRepository._account_clause("account-1")
    assert predicate.left is BankTransaction.bank_account_id
    assert predicate.right.value == "account-1"


def test_missing_account_scope_does_not_change_legacy_batch_queries():
    assert ReconciliationRepository._account_clause(None) is True


def test_bank_transaction_keeps_legacy_batch_and_new_account_fields():
    assert "batch_id" in BankTransaction.__table__.c
    assert "bank_account_id" in BankTransaction.__table__.c
