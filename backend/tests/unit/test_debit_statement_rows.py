"""Debit markers survive from a bank statement through reconciliation into the Tally voucher."""

import xml.etree.ElementTree as ET
from datetime import UTC, datetime
from decimal import Decimal

import pytest

from app.models.bank_transaction import BankTransaction
from app.models.razorpay_settlement import RazorpaySettlement
from app.repositories.reconciliation_repo import ReconciliationRepository
from app.services.reconciliation import ReconciliationEngine
from app.services.tally_export import build_tally_xml
from app.utils.csv_parser import BankCsvParser


@pytest.mark.parametrize("amount", ["₹ -1,200.00", "INR -1,200.00", "- ₹1,200.00", "1,200.00 Dr."])
async def test_debit_row_is_booked_as_money_leaving_the_bank(db_session, amount):
    statement = f'Date,Narration,Ref No,Amount\n{datetime.now(UTC):%d/%m/%Y},Chargeback,UTRCHARGEBACK1,"{amount}"\n'
    (row,) = BankCsvParser.parse_csv_stream(iter(statement.splitlines(keepends=True)))
    assert (row["amount"], row["direction"]) == (Decimal("1200.00"), "DEBIT")

    fields = ("row_hash", "date", "amount", "direction", "utr", "description", "raw_csv_row")
    bank_tx = BankTransaction(batch_id="debit_rows", **{name: row[name] for name in fields})
    settlement = RazorpaySettlement(
        settlement_id="setl_chargeback",
        amount=Decimal("97640.00"),
        gross_amount=Decimal("100000.00"),
        fees=Decimal("2000.00"),
        tax=Decimal("360.00"),
        utr="UTRCHARGEBACK1",
        settlement_created_at=datetime.now(UTC),
        raw_payload={},
    )
    db_session.add_all([bank_tx, settlement])
    await db_session.flush()
    repo = ReconciliationRepository(db_session)
    await ReconciliationEngine(repo).reconcile_batch([bank_tx], [settlement], batch_id="debit_rows")
    logs, _ = await repo.get_active_logs(batch_id="debit_rows")
    assert [(log.match_status, log.diagnostic_type) for log in logs] == [("MATCHED", "REVERSAL")]

    export = build_tally_xml(logs)
    lines = [
        (entry.findtext("LEDGERNAME"), entry.findtext("AMOUNT"), entry.findtext("ISDEEMEDPOSITIVE"))
        for entry in ET.fromstring(export.xml).iter("ALLLEDGERENTRIES.LIST")
    ]
    assert lines == [("Razorpay Clearing Account", "-1200.00", "Yes"), ("Bank Account", "1200.00", "No")]
    assert export.skipped == []
