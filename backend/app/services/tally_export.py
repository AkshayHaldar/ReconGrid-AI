"""Tally Prime XML export: one balanced Journal voucher per matched gateway settlement.

A bank credit debits the bank (what actually landed), the gateway charge and the GST on that
charge, and credits the Razorpay clearing account with the gross settlement. A bank debit
(reversal or chargeback) credits the bank and debits the clearing account with the amount that
left. Amounts are Decimal end to end; a voucher whose debits do not equal its credit is left out
and reported, never written out unbalanced.
"""

import io
import xml.etree.ElementTree as ET
from collections.abc import Sequence
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal

from app.core.config import settings
from app.models.reconciliation_log import ReconciliationLog
from app.services.fee_profile import FeeProfile
from app.utils.money import calculate_standard_fees, to_decimal

BANK_LEDGER = "Bank Account"
GATEWAY_CHARGES_LEDGER = "Payment Gateway Charges"
INPUT_GST_LEDGER = "Input GST (18%)"
CLEARING_LEDGER = "Razorpay Clearing Account"
TDS_RECEIVABLE_LEDGER = "TDS Receivable (Sec 194-O)"
CUSTOMER_REFUNDS_LEDGER = "Customer Refunds Suspense"

ZERO = Decimal("0.00")


@dataclass(frozen=True)
class TallyExport:
    xml: str
    voucher_count: int
    skipped: list[str] = field(default_factory=list)


def _tally_amount(value: Decimal) -> str:
    return f"{value:.2f}"


def _validate_ledger_name(name: str) -> None:
    """Reject characters forbidden by XML 1.0 before serializing Tally vouchers."""
    if not name.strip() or any(
        not (code in (9, 10, 13) or 0x20 <= code <= 0xD7FF or 0xE000 <= code <= 0xFFFD or 0x10000 <= code <= 0x10FFFF)
        for code in map(ord, name)
    ):
        raise ValueError("Ledger names must be non-blank and contain only XML 1.0 characters")


def _ledger_entry(parent: ET.Element, ledger: str, amount: Decimal, *, debit: bool) -> None:
    """Tally writes debit amounts as negative with ISDEEMEDPOSITIVE=Yes, credits as positive."""
    entry = ET.SubElement(parent, "ALLLEDGERENTRIES.LIST")
    ET.SubElement(entry, "LEDGERNAME").text = ledger
    ET.SubElement(entry, "ISDEEMEDPOSITIVE").text = "Yes" if debit else "No"
    ET.SubElement(entry, "AMOUNT").text = _tally_amount(-amount if debit else amount)


def build_voucher_lines(
    log: ReconciliationLog,
    bank_ledger: str = BANK_LEDGER,
    *,
    charges_ledger: str = GATEWAY_CHARGES_LEDGER,
    gst_ledger: str = INPUT_GST_LEDGER,
    clearing_ledger: str = CLEARING_LEDGER,
    fee_profile: FeeProfile | None = None,
):
    """Return (debits, credit) as ledger/amount pairs, or None when the record is not postable."""
    bank, rzp = log.bank_transaction, log.rzp_settlement
    if log.match_status != "MATCHED" or bank is None or rzp is None:
        return None
    bank_amount = to_decimal(bank.amount)
    if bank.direction == "DEBIT":
        # Money left the bank. Fees, GST and TDS belong to the voucher of the original payout.
        return [(clearing_ledger, bank_amount)], (bank_ledger, bank_amount)
    gross = to_decimal(rzp.gross_amount) or to_decimal(rzp.amount)
    fee, tax = to_decimal(rzp.fees), to_decimal(rzp.tax)
    has_tds = log.diagnostic_type == "TDS_194O_DEDUCTION" or (
        log.diagnostic_type == "REFUND_ADJUSTED" and "TDS" in (log.diagnostic_note or "").upper()
    )
    tds = (gross * settings.TDS_194O_RATE).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP) if has_tds else ZERO
    refund = ZERO
    if log.diagnostic_type == "REFUND_ADJUSTED":
        try:
            refund = max(to_decimal((rzp.raw_payload or {}).get("refund_total")), ZERO)
        except (ValueError, TypeError):
            # Invalid source data must not abort an otherwise exportable batch.
            refund = ZERO

    # Diagnostics can match a TDS/refund payout using estimated MDR when the gateway sent
    # no fee fields. Only book that estimate if it restores the exact voucher balance.
    if fee + tax == ZERO and (tds > ZERO or refund > ZERO or fee_profile):
        estimates = [fee_profile.charges(rule, gross) for rule in fee_profile.rules] if fee_profile else []
        # The standard estimate stays as the last resort: a row reconciled before the profile
        # was saved or edited may balance only with it.
        estimates.append(
            calculate_standard_fees(gross, mdr_rate=settings.DEFAULT_MDR_RATE, gst_rate=settings.GST_RATE)[:2]
        )
        for estimated_fee, estimated_tax in estimates:
            if bank_amount + tds + refund + estimated_fee + estimated_tax == gross:
                fee, tax = estimated_fee, estimated_tax
                break

    debits = [
        (bank_ledger, bank_amount),
        (charges_ledger, fee),
        (gst_ledger, tax),
        (TDS_RECEIVABLE_LEDGER, tds),
        (CUSTOMER_REFUNDS_LEDGER, refund),
    ]

    return [(name, amt) for name, amt in debits if amt != ZERO], (clearing_ledger, gross)


def is_balanced(debits, credit) -> bool:
    return sum((amt for _, amt in debits), ZERO) - credit[1] == ZERO


def build_tally_xml(
    logs: Sequence[ReconciliationLog],
    bank_ledger: str = BANK_LEDGER,
    *,
    charges_ledger: str = GATEWAY_CHARGES_LEDGER,
    gst_ledger: str = INPUT_GST_LEDGER,
    clearing_ledger: str = CLEARING_LEDGER,
    fee_profile: FeeProfile | None = None,
) -> TallyExport:
    for ledger_name in (bank_ledger, charges_ledger, gst_ledger, clearing_ledger):
        _validate_ledger_name(ledger_name)

    envelope = ET.Element("ENVELOPE")
    header = ET.SubElement(envelope, "HEADER")
    ET.SubElement(header, "TALLYREQUEST").text = "Import Data"
    body = ET.SubElement(envelope, "BODY")
    import_data = ET.SubElement(body, "IMPORTDATA")
    request_desc = ET.SubElement(import_data, "REQUESTDESC")
    ET.SubElement(request_desc, "REPORTNAME").text = "Vouchers"
    request_data = ET.SubElement(import_data, "REQUESTDATA")

    count = 0
    skipped: list[str] = []
    for log in logs:
        settlement = log.rzp_settlement
        if settlement is None:
            continue
        lines = build_voucher_lines(
            log,
            bank_ledger,
            charges_ledger=charges_ledger,
            gst_ledger=gst_ledger,
            clearing_ledger=clearing_ledger,
            fee_profile=fee_profile,
        )
        if lines is None:
            continue
        debits, credit = lines
        setl_id = settlement.settlement_id
        if not is_balanced(debits, credit):
            skipped.append(setl_id)
            continue

        message = ET.SubElement(request_data, "TALLYMESSAGE")
        message.set("xmlns:UDF", "TallyUDF")
        voucher = ET.SubElement(message, "VOUCHER", {"VCHTYPE": "Journal", "ACTION": "Create"})
        ET.SubElement(voucher, "DATE").text = log.bank_transaction.date.strftime("%Y%m%d")
        ET.SubElement(voucher, "VOUCHERTYPENAME").text = "Journal"
        ET.SubElement(voucher, "VOUCHERNUMBER").text = setl_id
        kind = "reversal" if log.bank_transaction.direction == "DEBIT" else "settlement"
        ET.SubElement(voucher, "NARRATION").text = f"Razorpay {kind} {setl_id} UTR {log.bank_transaction.utr or 'N/A'}"
        for ledger, amount in debits:
            _ledger_entry(voucher, ledger, amount, debit=True)
        _ledger_entry(voucher, credit[0], credit[1], debit=False)
        count += 1

    ET.indent(envelope)
    buf = io.StringIO()
    ET.ElementTree(envelope).write(buf, encoding="unicode", xml_declaration=False)
    return TallyExport(xml=buf.getvalue(), voucher_count=count, skipped=skipped)
