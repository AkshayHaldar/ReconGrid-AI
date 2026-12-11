"""Property-based tests (Hypothesis) for currency math, diagnostics and row conservation.

These complement the hand-picked examples in test_money.py, test_diagnostics.py and
test_reconciliation_engine_edges.py by exploring rounding, tolerance and combination edge cases.
All data is synthetic.
"""

import asyncio
import uuid
from datetime import UTC, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal

from hypothesis import event, given, settings
from hypothesis import strategies as st
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.core.database import Base
from app.models.bank_transaction import BankTransaction
from app.models.razorpay_settlement import RazorpaySettlement
from app.repositories.reconciliation_repo import ReconciliationRepository
from app.services.diagnostics import DiagnosticResult, DiagnosticsService
from app.services.reconciliation import ReconciliationEngine
from app.utils.money import format_inr, paise_to_rupees, rupees_to_paise, to_decimal

PENNY = Decimal("0.01")
MAX_AMOUNT = Decimal("10000000.00")
VALID_STATUSES = {"MATCHED", "SUGGESTED", "CONFLICT", "EXCEPTION", "PENDING_SETTLEMENT_DATA"}

# Positive rupee amounts with exactly two decimal places.
rupee_amounts = st.decimals(min_value=PENNY, max_value=MAX_AMOUNT, places=2)
# Signed amounts, for the accounting-negative round trip.
signed_amounts = st.decimals(min_value=-MAX_AMOUNT, max_value=MAX_AMOUNT, places=2)
# Integer paise as Razorpay sends them.
paise_values = st.integers(min_value=0, max_value=int(MAX_AMOUNT * 100))
# Finer than paise, so the ROUND_HALF_UP boundary is actually exercised.
fine_amounts = st.decimals(min_value=Decimal("0"), max_value=MAX_AMOUNT, places=4)

PROPERTY = settings(max_examples=100, deadline=None)


def _assert_money(value: Decimal) -> None:
    assert isinstance(value, Decimal) and not isinstance(value, float)
    assert value.is_finite()
    assert value == value.quantize(PENNY)


# --- money.py ---


@PROPERTY
@given(rupees=rupee_amounts)
def test_rupees_paise_round_trip_is_exact(rupees: Decimal):
    paise = rupees_to_paise(rupees)
    assert isinstance(paise, int) and not isinstance(paise, bool)
    assert paise == int(rupees * 100)
    back = paise_to_rupees(paise)
    _assert_money(back)
    assert back == rupees


@PROPERTY
@given(paise=paise_values)
def test_paise_rupees_round_trip_is_exact(paise: int):
    rupees = paise_to_rupees(paise)
    _assert_money(rupees)
    assert rupees_to_paise(rupees) == paise
    # Same answer when the paise arrive as a string or a Decimal.
    assert paise_to_rupees(str(paise)) == rupees
    assert paise_to_rupees(Decimal(paise)) == rupees


@PROPERTY
@given(amount=fine_amounts)
def test_to_decimal_rounds_half_up_to_paise(amount: Decimal):
    result = to_decimal(amount)
    _assert_money(result)
    assert result == amount.quantize(PENNY, rounding=ROUND_HALF_UP)
    # Rounding never moves an amount by more than half a paisa.
    assert abs(result - amount) <= Decimal("0.005")
    # Idempotent.
    assert to_decimal(result) == result
    # Rounding through paise gives the same answer as rounding rupees directly.
    assert paise_to_rupees(rupees_to_paise(amount)) == result


@PROPERTY
@given(amount=signed_amounts)
def test_format_inr_round_trips_through_to_decimal(amount: Decimal):
    text = format_inr(amount)
    assert isinstance(text, str)
    assert to_decimal(text) == amount
    assert text.startswith("(₹ ") == (amount < 0)


@PROPERTY
@given(amount=rupee_amounts)
def test_format_inr_uses_indian_grouping(amount: Decimal):
    body = format_inr(amount)[2:]
    int_part, dec_part = body.split(".")
    assert len(dec_part) == 2
    groups = int_part.split(",")
    if len(groups) > 1:
        assert len(groups[-1]) == 3
        assert all(len(g) == 2 for g in groups[1:-1])
        assert 1 <= len(groups[0]) <= 2
    else:
        assert len(int_part) <= 3
    assert "".join(groups) == f"{amount:.2f}".split(".")[0]


# --- DiagnosticsService.evaluate_delta ---

DIAG_TYPES = {
    "EXACT_MATCH",
    "FEE_DEDUCTION",
    "REFUND_ADJUSTED",
    "REVERSAL",
    "FX_ADJUSTMENT",
    "TDS_194O",
    "UNRESOLVED",
}

optional_money = st.one_of(st.none(), st.decimals(min_value=Decimal("0"), max_value=MAX_AMOUNT, places=2))


@st.composite
def settlement_payloads(draw):
    payload: dict = {}
    refund = draw(optional_money)
    if refund is not None:
        payload["refund_total"] = refund
    fx = draw(optional_money)
    if fx is not None:
        payload["fx_fee"] = fx
    return payload


@PROPERTY
@given(
    bank_amount=st.decimals(min_value=Decimal("0"), max_value=MAX_AMOUNT, places=2),
    direction=st.sampled_from(["CREDIT", "DEBIT"]),
    net=st.decimals(min_value=Decimal("0"), max_value=MAX_AMOUNT, places=2),
    gross=st.decimals(min_value=Decimal("0"), max_value=MAX_AMOUNT, places=2),
    fees=st.decimals(min_value=Decimal("0"), max_value=Decimal("1000000.00"), places=2),
    tax=st.decimals(min_value=Decimal("0"), max_value=Decimal("1000000.00"), places=2),
    tolerance=st.decimals(min_value=Decimal("0.00"), max_value=Decimal("100.00"), places=2),
    persisted_refund=st.decimals(min_value=Decimal("0"), max_value=MAX_AMOUNT, places=2),
    payload=settlement_payloads(),
)
def test_evaluate_delta_never_crashes_and_never_returns_float(
    bank_amount, direction, net, gross, fees, tax, tolerance, persisted_refund, payload
):
    bank = BankTransaction(
        date=datetime(2026, 8, 24, tzinfo=UTC),
        amount=bank_amount,
        direction=direction,
        description="CMS/RAZORPAY",
        row_hash="prop",
    )
    setl = RazorpaySettlement(
        settlement_id="setl_prop",
        amount=net,
        gross_amount=gross,
        fees=fees,
        tax=tax,
        raw_payload=payload,
    )
    result = DiagnosticsService.evaluate_delta(bank, setl, tolerance, persisted_refund_total=persisted_refund)

    assert isinstance(result, DiagnosticResult)
    assert result.match_status in {"MATCHED", "EXCEPTION"}
    assert result.diagnostic_type in DIAG_TYPES
    assert isinstance(result.diagnostic_note, str) and result.diagnostic_note
    _assert_money(result.delta_amount)
    assert not any(isinstance(field, float) for field in result)


@PROPERTY
@given(
    bank_amount=rupee_amounts,
    net=rupee_amounts,
    tolerance=st.decimals(min_value=Decimal("0.00"), max_value=Decimal("10.00"), places=2),
)
def test_evaluate_delta_exact_match_follows_tolerance_boundary(bank_amount, net, tolerance):
    bank = BankTransaction(
        date=datetime(2026, 8, 24, tzinfo=UTC),
        amount=bank_amount,
        direction="CREDIT",
        description="CMS/RAZORPAY",
        row_hash="prop",
    )
    setl = RazorpaySettlement(settlement_id="setl_prop", amount=net, gross_amount=net, fees=PENNY * 0, tax=PENNY * 0)
    result = DiagnosticsService.evaluate_delta(bank, setl, tolerance)
    if abs(bank_amount - net) <= tolerance:
        assert result.diagnostic_type == "EXACT_MATCH"
        assert result.match_status == "MATCHED"
        assert result.delta_amount == Decimal("0.00")


# --- ReconciliationEngine.reconcile_batch row conservation ---

BASE_DATE = datetime(2026, 8, 24, tzinfo=UTC)
UTR_POOL = ["CMS000000000001", "CMS000000000002", "CMS000000000003", "UTIB26082400042"]


@st.composite
def synthetic_batches(draw):
    settlements = draw(
        st.lists(
            st.fixed_dictionaries(
                {
                    "net": st.decimals(min_value=Decimal("0.01"), max_value=Decimal("500000.00"), places=2),
                    "fee": st.decimals(min_value=Decimal("0"), max_value=Decimal("5000.00"), places=2),
                    "tax": st.decimals(min_value=Decimal("0"), max_value=Decimal("1000.00"), places=2),
                    "utr": st.one_of(st.none(), st.sampled_from(UTR_POOL)),
                    "day": st.integers(min_value=-5, max_value=5),
                }
            ),
            max_size=5,
        )
    )
    bank_rows = draw(
        st.lists(
            st.fixed_dictionaries(
                {
                    "amount": st.decimals(min_value=Decimal("0.01"), max_value=Decimal("500000.00"), places=2),
                    "direction": st.sampled_from(["CREDIT", "DEBIT"]),
                    "utr": st.one_of(st.none(), st.sampled_from(UTR_POOL)),
                    "day": st.integers(min_value=-5, max_value=5),
                    # Sometimes copy a settlement's net amount so every tier gets exercised.
                    "copy_settlement": st.one_of(st.none(), st.integers(min_value=0, max_value=4)),
                    # Rows dated today fall inside the pending-settlement window.
                    "recent": st.booleans(),
                }
            ),
            max_size=6,
        )
    )
    return settlements, bank_rows


async def _run_batch(settlement_specs, bank_specs) -> tuple[list, list[str]]:
    engine = create_async_engine(
        "sqlite+aiosqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        factory = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
        batch_id = f"prop_{uuid.uuid4().hex[:12]}"
        async with factory() as session:
            settlements = []
            for spec in settlement_specs:
                settlements.append(
                    RazorpaySettlement(
                        settlement_id=f"setl_{uuid.uuid4().hex[:16]}",
                        amount=spec["net"],
                        gross_amount=spec["net"] + spec["fee"] + spec["tax"],
                        fees=spec["fee"],
                        tax=spec["tax"],
                        utr=spec["utr"],
                        status="processed",
                        settlement_created_at=BASE_DATE + timedelta(days=spec["day"]),
                    )
                )
            bank_txs = []
            for spec in bank_specs:
                amount = spec["amount"]
                if spec["copy_settlement"] is not None and settlement_specs:
                    amount = settlement_specs[spec["copy_settlement"] % len(settlement_specs)]["net"]
                bank_txs.append(
                    BankTransaction(
                        batch_id=batch_id,
                        row_hash=uuid.uuid4().hex,
                        date=datetime.now(UTC) if spec["recent"] else BASE_DATE + timedelta(days=spec["day"]),
                        amount=amount,
                        direction=spec["direction"],
                        utr=spec["utr"],
                        description="CMS/RAZORPAY SETTLEMENT",
                    )
                )
            session.add_all([*settlements, *bank_txs])
            await session.flush()
            engine_under_test = ReconciliationEngine(ReconciliationRepository(session))
            logs = await engine_under_test.reconcile_batch(bank_txs, settlements, batch_id=batch_id)
            return list(logs), [tx.id for tx in bank_txs]
    finally:
        await engine.dispose()


@settings(max_examples=100, deadline=None)
@given(batch=synthetic_batches())
def test_reconcile_batch_conserves_every_bank_row(batch):
    settlement_specs, bank_specs = batch
    logs, bank_ids = asyncio.run(_run_batch(settlement_specs, bank_specs))

    by_status = {status: 0 for status in VALID_STATUSES}
    for log in logs:
        assert log.match_status in VALID_STATUSES
        by_status[log.match_status] += 1
        event(f"status={log.match_status}")

    # matched + suggested + conflict + exception + pending == len(bank_transactions)
    assert sum(by_status.values()) == len(bank_ids)
    assert len(logs) == len(bank_ids)
    # Each bank row is decided exactly once.
    assert sorted(log.bank_tx_id for log in logs) == sorted(bank_ids)

    for log in logs:
        _assert_money(log.delta_amount)
        assert not log.superseded
        assert isinstance(log.diagnostic_note, str) and log.diagnostic_note
