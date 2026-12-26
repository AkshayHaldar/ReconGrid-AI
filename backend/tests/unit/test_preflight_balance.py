from app.services.batch_lock import evaluate_preflight


def _summary(**overrides):
    base = {
        "total_unresolved_variance": "0.00",
        "conflict_count": 0,
        "pending_count": 0,
        "total_records": 3,
        "exception_count": 0,
        "suggested_count": 0,
    }
    base.update(overrides)
    return base


def test_clean_batch_passes_every_check():
    result = evaluate_preflight(_summary())
    assert result.can_lock


def test_open_conflict_or_pending_row_blocks_even_with_zero_variance():
    assert not evaluate_preflight(_summary(conflict_count=1)).can_lock
    assert not evaluate_preflight(_summary(pending_count=1)).can_lock
    assert not evaluate_preflight(_summary(exception_count=1)).can_lock
    assert not evaluate_preflight(_summary(suggested_count=1)).can_lock
