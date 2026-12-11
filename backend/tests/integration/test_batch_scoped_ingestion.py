"""Row identity is scoped to a batch, and identical rows of one statement are all kept."""

import io

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.main import app
from app.models.bank_transaction import BankTransaction
from app.models.reconciliation_log import ReconciliationLog
from app.utils.csv_parser import BankCsvParser, compute_row_hash

HEADER = "Date,Chq/Ref No.,Narration,Deposit Amt.,Withdrawal Amt.\n"
CHARGE = "24/08/2026,,BANK CHARGES,0.00,177.00\n"
TRANSFER = "24/08/2026,,IMPS TRANSFER,5000.00,0.00\n"
BALANCE_HEADER = "Date,Narration,Withdrawal Amt.,Deposit Amt.,Closing Balance\n"


async def _upload(csv_text: str, batch_id: str) -> dict:
    files = {"file": ("statement.csv", io.BytesIO(csv_text.encode()), "text/csv")}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.post("/api/v1/bank/upload", data={"batch_id": batch_id}, files=files)
    assert resp.status_code == 200, resp.text
    return resp.json()["data"]


async def _rows(session: AsyncSession, batch_id: str) -> list[BankTransaction]:
    stmt = select(BankTransaction).where(BankTransaction.batch_id == batch_id)
    rows = list((await session.execute(stmt)).scalars())
    await session.commit()  # release the read snapshot before the next upload writes
    return rows


def _counts(result: dict) -> tuple[int, int]:
    return result["inserted_count"], result["duplicate_count"]


async def test_identical_rows_in_one_statement_are_both_ingested_and_reconciled(db_session: AsyncSession):
    result = await _upload(HEADER + CHARGE + CHARGE, "hdfc")

    assert _counts(result) == (2, 0)
    assert result["reconciled_immediately"] == 2
    rows = await _rows(db_session, "hdfc")
    assert [str(r.amount) for r in rows] == ["177.00", "177.00"]
    assert len({r.row_hash for r in rows}) == 2
    logs = (await db_session.execute(select(ReconciliationLog))).scalars().all()
    assert {log.bank_tx_id for log in logs} == {r.id for r in rows}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        status = (await client.get("/api/v1/reconciliation/hdfc/status")).json()["data"]
    assert (status["total_records"], status["total_debit_amount"]) == (2, "354.00")


async def test_reuploading_the_same_statement_to_the_same_batch_is_idempotent(db_session: AsyncSession):
    statement = HEADER + CHARGE + CHARGE
    await _upload(statement, "hdfc")
    before = {r.id for r in await _rows(db_session, "hdfc")}

    again = await _upload(statement, "hdfc")

    assert _counts(again) == (0, 2)
    assert again["reconciled_immediately"] == 0
    assert {r.id for r in await _rows(db_session, "hdfc")} == before


async def test_the_same_statement_goes_into_two_batches_independently(db_session: AsyncSession):
    statement = HEADER + CHARGE + CHARGE + TRANSFER

    first = await _upload(statement, "hdfc")
    second = await _upload(statement, "icici")

    assert _counts(first) == _counts(second) == (3, 0)
    assert second["reconciled_immediately"] == 3
    hdfc, icici = await _rows(db_session, "hdfc"), await _rows(db_session, "icici")
    assert sorted(r.row_hash for r in hdfc) == sorted(r.row_hash for r in icici)
    assert not {r.id for r in hdfc} & {r.id for r in icici}
    assert _counts(await _upload(statement, "icici")) == (0, 3)


async def test_longer_statement_adds_only_the_new_occurrences(db_session: AsyncSession):
    await _upload(HEADER + CHARGE + TRANSFER, "hdfc")

    # Same day exported again later: one more identical charge, rows listed in another order.
    later = await _upload(HEADER + TRANSFER + CHARGE + CHARGE + CHARGE, "hdfc")

    assert _counts(later) == (2, 2)
    assert len(await _rows(db_session, "hdfc")) == 4
    assert _counts(await _upload(HEADER + CHARGE + CHARGE + CHARGE + TRANSFER, "hdfc")) == (0, 4)


async def test_database_enforces_uniqueness_per_batch(db_session: AsyncSession):
    await _upload(HEADER + CHARGE, "hdfc")
    (stored,) = await _rows(db_session, "hdfc")
    copy = {c: getattr(stored, c) for c in ("row_hash", "date", "amount", "direction", "description")}

    db_session.add(BankTransaction(batch_id="icici", **copy))
    await db_session.commit()
    db_session.add(BankTransaction(batch_id="hdfc", **copy))
    with pytest.raises(IntegrityError):
        await db_session.commit()
    await db_session.rollback()


def test_first_occurrence_keeps_the_hash_stored_by_earlier_versions():
    rows = list(BankCsvParser.parse_csv_stream(iter((HEADER + CHARGE + CHARGE).splitlines(keepends=True))))

    legacy = compute_row_hash(rows[0]["date"], rows[0]["amount"], "DEBIT", None, "BANK CHARGES")
    assert rows[0]["row_hash"] == legacy
    assert rows[1]["row_hash"] != legacy
    # Each parsed file starts counting again.
    again = list(BankCsvParser.parse_csv_stream(iter((HEADER + CHARGE + CHARGE).splitlines(keepends=True))))
    assert [r["row_hash"] for r in again] == [r["row_hash"] for r in rows]


@pytest.mark.parametrize("newest_first", [False, True])
async def test_balanced_statement_passes_the_balance_check(newest_first: bool):
    lines = [
        '24/08/2026,SALARY,,"10,000.00","1,10,000.00"\n',
        '24/08/2026,BANK CHARGES,177.00,,"1,09,823.00"\n',
        '24/08/2026,BANK CHARGES,177.00,,"1,09,646.00"\n',
        '25/08/2026,IMPS TRANSFER,,5000.00,"1,14,646.00 Cr"\n',
    ]
    if newest_first:
        lines.reverse()

    result = await _upload(BALANCE_HEADER + "".join(lines), "balance")

    assert result["inserted_count"] == 4
    assert result["balance_check"] == {
        "is_balanced": True,
        "opening_balance": "100000.00",
        "total_credits": "15000.00",
        "total_debits": "354.00",
        "expected_closing_balance": "114646.00",
        "closing_balance": "114646.00",
        "difference": "0.00",
    }


@pytest.mark.parametrize("newest_first", [False, True])
async def test_single_day_statement_order_is_read_from_the_balances(newest_first: bool):
    lines = [
        "24/08/2026,A,,100.00,1100.00\n",
        "24/08/2026,B,300.00,,800.00\n",
        "24/08/2026,C,,50.00,850.00\n",
    ]
    if newest_first:
        lines.reverse()

    check = (await _upload(BALANCE_HEADER + "".join(lines), "one-day"))["balance_check"]

    assert check["is_balanced"] is True
    assert (check["opening_balance"], check["closing_balance"]) == ("1000.00", "850.00")


async def test_missing_row_is_reported_and_the_rest_is_still_imported():
    statement = BALANCE_HEADER + (
        "24/08/2026,A,,100.00,1100.00\n"
        "25/08/2026,B,,200.00,1300.00\n"
        # a 400.00 debit that the export lost sat here
        "27/08/2026,D,,50.00,950.00\n"
    )

    result = await _upload(statement, "gap")

    assert result["inserted_count"] == 3
    assert result["validation_errors"] == []
    check = result["balance_check"]
    assert check["is_balanced"] is False
    assert (check["expected_closing_balance"], check["closing_balance"], check["difference"]) == (
        "1350.00",
        "950.00",
        "-400.00",
    )


async def test_overdrawn_balances_are_signed():
    statement = BALANCE_HEADER + (
        "24/08/2026,A,500.00,,400.00 Dr\n"
        "25/08/2026,B,,1000.00,600.00 Cr\n"
    )

    check = (await _upload(statement, "overdraft"))["balance_check"]

    assert check["is_balanced"] is True
    assert check["opening_balance"] == "100.00"


@pytest.mark.parametrize(
    "statement",
    [
        HEADER + CHARGE + TRANSFER,  # no balance column
        BALANCE_HEADER + "24/08/2026,A,,100.00,1100.00\n",  # one row cannot be checked
        BALANCE_HEADER + "24/08/2026,A,,100.00,-\n25/08/2026,B,,100.00,1200.00\n",  # first balance missing
        BALANCE_HEADER + "24/08/2026,A,,100.00,1100.00\n25/08/2026,B,,100.00,n/a 1\n",  # unreadable
    ],
)
async def test_balance_check_is_skipped_without_usable_balances(statement: str):
    result = await _upload(statement, "no-balance")

    assert result["balance_check"] is None
    assert result["validation_errors"] == []
