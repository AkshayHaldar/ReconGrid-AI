"""Zoho Books Manual Journal CSV export: one balanced journal per matched settlement.

Zoho Books imports manual journals as CSV rows with one debit or credit line per row.
The accounting lines come from the same ``build_voucher_lines`` / ``is_balanced`` rules
as the Tally Prime export, so both exports post identical debits and credits.
"""

import csv
import io
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from decimal import Decimal

from app.models.reconciliation_log import ReconciliationLog
from app.services.tally_export import (
    BANK_LEDGER,
    CLEARING_LEDGER,
    GATEWAY_CHARGES_LEDGER,
    INPUT_GST_LEDGER,
    build_voucher_lines,
    is_balanced,
)

ZOHO_JOURNAL_HEADERS = (
    "Journal Date",
    "Journal Number",
    "Reference Number",
    "Notes",
    "Account Name",
    "Description",
    "Debit",
    "Credit",
)
ZOHO_COLUMNS = ZOHO_JOURNAL_HEADERS
ZERO = Decimal("0.00")


@dataclass(frozen=True)
class ZohoExport:
    csv: str
    voucher_count: int
    skipped: list[str] = field(default_factory=list)

    @property
    def csv_content(self) -> str:
        return self.csv

    @property
    def journal_count(self) -> int:
        return self.voucher_count


def _csv_text(value: str | None) -> str:
    """Keep exported text literal when spreadsheet apps interpret CSV cells."""
    text = value or ""
    if text and (text[0] in "=+-@\t\r\n" or text.lstrip(" \t\r\n\v\f\ufeff").startswith(("=", "+", "-", "@"))):
        return "'" + text
    return text


def _skipped_id(log: ReconciliationLog) -> str:
    if log.rzp_settlement is not None:
        return log.rzp_settlement.settlement_id
    return log.rzp_settlement_id or log.id or "unknown"


def build_zoho_csv(
    logs: Sequence[ReconciliationLog],
    bank_ledger: str = BANK_LEDGER,
    *,
    charges_ledger: str = GATEWAY_CHARGES_LEDGER,
    gst_ledger: str = INPUT_GST_LEDGER,
    clearing_ledger: str = CLEARING_LEDGER,
    sanitize: Callable[[str | None], str] | None = None,
) -> ZohoExport:
    """Serialize matched settlements as Zoho Books Manual Journal import rows."""
    safe = sanitize or _csv_text
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(ZOHO_JOURNAL_HEADERS)

    count = 0
    skipped: list[str] = []
    for log in logs:
        if log.match_status != "MATCHED":
            continue

        bank = log.bank_transaction
        rzp = log.rzp_settlement
        if bank is None or rzp is None:
            skipped.append(_skipped_id(log))
            continue

        lines = build_voucher_lines(
            log,
            bank_ledger,
            charges_ledger=charges_ledger,
            gst_ledger=gst_ledger,
            clearing_ledger=clearing_ledger,
        )
        if lines is None:
            skipped.append(_skipped_id(log))
            continue
        debits, credit = lines
        setl_id = rzp.settlement_id
        if not is_balanced(debits, credit):
            skipped.append(setl_id)
            continue

        kind = "reversal" if bank.direction == "DEBIT" else "settlement"
        utr = bank.utr or "N/A"
        narration = f"Razorpay {kind} {setl_id} UTR {utr}"
        notes = f"{narration} - {log.diagnostic_note}" if log.diagnostic_note else narration
        description = bank.description or narration
        journal_date = safe(bank.date.strftime("%Y-%m-%d"))
        journal_number = safe(setl_id)
        reference = safe(bank.utr or "")
        safe_notes = safe(notes)
        safe_description = safe(description)

        def add_row(account: str, debit: Decimal, credit_amount: Decimal) -> None:
            writer.writerow(
                [
                    journal_date,
                    journal_number,
                    reference,
                    safe_notes,
                    safe(account),
                    safe_description,
                    safe(f"{debit:.2f}"),
                    safe(f"{credit_amount:.2f}"),
                ]
            )

        for ledger, amount in debits:
            add_row(ledger, amount, ZERO)
        add_row(credit[0], ZERO, credit[1])
        count += 1

    return ZohoExport(csv=output.getvalue(), voucher_count=count, skipped=skipped)


def build_zoho_export(
    logs: Sequence[ReconciliationLog],
    bank_ledger: str = BANK_LEDGER,
    *,
    charges_ledger: str = GATEWAY_CHARGES_LEDGER,
    gst_ledger: str = INPUT_GST_LEDGER,
    clearing_ledger: str = CLEARING_LEDGER,
    sanitize: Callable[[str | None], str] | None = None,
) -> ZohoExport:
    """Alias for :func:`build_zoho_csv`."""
    return build_zoho_csv(
        logs,
        bank_ledger,
        charges_ledger=charges_ledger,
        gst_ledger=gst_ledger,
        clearing_ledger=clearing_ledger,
        sanitize=sanitize,
    )


build_zoho_journals_csv = build_zoho_csv
