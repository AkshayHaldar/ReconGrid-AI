"""Bank statement CSV and PDF ingestion service with password decryption and OCR support."""

from fastapi import HTTPException, UploadFile, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.logging import logger
from app.models.bank_account import BankAccount, LEGACY_DEFAULT_ACCOUNT_ID
from app.models.reconciliation_log import ReconciliationBatch
from app.repositories.bank_repo import BankRepository
from app.repositories.reconciliation_repo import ReconciliationRepository
from app.repositories.settlement_repo import SettlementRepository
from app.schemas.bank import BankUploadResponse
from app.services.batch_lock import ensure_batch_unlocked
from app.services.reconciliation import ReconciliationEngine
from app.utils.csv_parser import BankCsvParser
from app.utils.pdf_parser import (
    BANK_PASSWORD_FORMATS,
    BankPdfParser,
    PdfInvalidPasswordError,
    PdfPasswordRequiredError,
)


class IngestionService:
    def __init__(self, session: AsyncSession):
        self.session = session
        self.bank_repo = BankRepository(session)
        self.settlement_repo = SettlementRepository(session)
        self.recon_repo = ReconciliationRepository(session)
        self.engine = ReconciliationEngine(self.recon_repo)

    async def ingest_statement(
        self,
        file: UploadFile,
        batch_id: str = "default",
        password: str | None = None,
        column_mappings: str | dict | None = None,
        bank_account_id: str | None = None,
    ) -> BankUploadResponse:
        """Parses bank statement (CSV or PDF), records transactions, and runs reconciliation."""
        filename = file.filename or "statement.csv"
        ext = filename.lower().split(".")[-1] if "." in filename else ""
        effective_account_id = bank_account_id or (
            LEGACY_DEFAULT_ACCOUNT_ID if batch_id == "default" else None
        )

        # Validate file type with generous browser & OS MIME type fallback
        content_type = (file.content_type or "").lower().strip()
        valid_csv = ext in {"csv", "txt"} or content_type in {
            "text/csv",
            "application/vnd.ms-excel",
            "text/plain",
            "application/octet-stream",
            "text/comma-separated-values",
            "application/csv",
            "text/x-csv",
        }
        valid_pdf = ext == "pdf" or content_type in {
            "application/pdf",
            "application/x-pdf",
            "application/acrobat",
            "applications/vnd.pdf",
            "text/pdf",
            "text/x-pdf",
        }

        batch_exists = await self.session.scalar(
            select(ReconciliationBatch.batch_id).where(ReconciliationBatch.batch_id == batch_id)
        )
        if batch_exists is None and effective_account_id != LEGACY_DEFAULT_ACCOUNT_ID:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Reconciliation batch was not found.")

        if not (valid_csv or valid_pdf):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Invalid file type for '{filename}'. Only CSV and PDF bank statements are supported.",
            )

        if effective_account_id:
            account = await self.session.scalar(
                select(BankAccount).where(BankAccount.id == effective_account_id, BankAccount.is_active.is_(True))
            )
            if account is None:
                raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Bank account was not found or is inactive.")
            if account.id != LEGACY_DEFAULT_ACCOUNT_ID and account.batch_id != batch_id:
                raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Bank account is not assigned to this batch.")

        # Read contents with streaming size safeguard
        max_bytes = settings.MAX_CSV_UPLOAD_MB * 1024 * 1024
        contents = await file.read(max_bytes + 1)
        if len(contents) > max_bytes:
            raise HTTPException(
                status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                detail=f"File exceeds maximum allowed size of {settings.MAX_CSV_UPLOAD_MB} MB.",
            )

        parsed_rows = []

        if valid_pdf:
            try:
                parsed_rows = BankPdfParser.parse_pdf(contents, password=password)
            except PdfPasswordRequiredError:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail={
                        "code": "PASSWORD_REQUIRED",
                        "message": "This bank statement PDF is password-protected. Please enter your PDF password.",
                        "hints": BANK_PASSWORD_FORMATS,
                    },
                )
            except PdfInvalidPasswordError as ex:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail={
                        "code": "INVALID_PASSWORD",
                        "message": str(ex),
                        "hints": BANK_PASSWORD_FORMATS,
                    },
                )
            except Exception as ex:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"Failed to parse bank statement PDF: {ex!s}",
                )
        else:
            # Parse CSV
            try:
                text_data = contents.decode("utf-8-sig", errors="replace")
            except Exception:
                text_data = contents.decode("latin-1", errors="replace")

            parsed_mappings: dict[str, str] | None = None
            if column_mappings:
                if isinstance(column_mappings, str):
                    try:
                        import json

                        loaded = json.loads(column_mappings)
                        if isinstance(loaded, dict):
                            parsed_mappings = {
                                str(k).strip(): str(v).strip()
                                for k, v in loaded.items()
                                if v is not None and str(v).strip() != ""
                            }
                    except Exception as ex:
                        logger.warning("invalid_column_mappings_json", error=str(ex))
                elif isinstance(column_mappings, dict):
                    parsed_mappings = {
                        str(k).strip(): str(v).strip()
                        for k, v in column_mappings.items()
                        if v is not None and str(v).strip() != ""
                    }

            lines = text_data.splitlines(keepends=True)
            parsed_rows = list(BankCsvParser.parse_csv_stream(iter(lines), custom_mappings=parsed_mappings))

        if not parsed_rows:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="No valid bank transaction rows could be parsed from the uploaded file.",
            )

        # Hold the batch lock from the first write until commit, so a webhook or sync on the same batch
        # cannot commit an older reconciliation snapshot over this one. It is taken before the audit
        # chain lock because every other writer gets that one later, when it flushes new log rows.
        # A signed-off period takes no new rows, so an upload cannot overwrite approved decisions.
        await ensure_batch_unlocked(self.recon_repo, batch_id)
        await self.recon_repo.lock_batch_before_upload(batch_id)
        await self.recon_repo.lock_claim_mutation(batch_id)
        inserted_count = 0
        duplicate_count = 0
        uploaded_txs = {}
        validation_errors: list[str] = []
        valid_rows_count = 0

        for row in parsed_rows:
            if "validation_error" in row:
                validation_errors.append(row["validation_error"])
                continue
            valid_rows_count += 1
            row["batch_id"] = batch_id
            if effective_account_id:
                row["bank_account_id"] = effective_account_id
            tx, created = await self.bank_repo.upsert_transaction(row)
            # A globally duplicated row belongs only to the batch that first imported it.
            if tx.batch_id == batch_id:
                uploaded_txs[tx.id] = tx
            if created:
                inserted_count += 1
            else:
                duplicate_count += 1

        if valid_rows_count == 0 and validation_errors:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail={
                    "code": "STATEMENT_VALIDATION_ERROR",
                    "message": "All transaction rows in uploaded statement failed validation.",
                    "errors": validation_errors,
                },
            )

        for tx in await self.bank_repo.get_pending_by_batch(batch_id):
            uploaded_txs.setdefault(tx.id, tx)

        # Fetch available settlements to run deterministic reconciliation
        settlements = await self.settlement_repo.get_available_for_batch(batch_id)

        # Run reconciliation pipeline
        reconciled_logs = await self.engine.reconcile_batch(
            bank_transactions=list(uploaded_txs.values()),
            settlements=settlements,
            batch_id=batch_id,
            incremental=True,
        )

        logger.info(
            "bank_statement_ingestion_completed",
            filename=filename,
            file_type="pdf" if valid_pdf else "csv",
            parsed_rows=len(parsed_rows),
            inserted=inserted_count,
            duplicates=duplicate_count,
            validation_errors=len(validation_errors),
            reconciled=len(reconciled_logs),
        )

        return BankUploadResponse(
            batch_id=batch_id,
            filename=filename,
            total_rows_parsed=len(parsed_rows),
            inserted_count=inserted_count,
            duplicate_count=duplicate_count,
            reconciled_immediately=len(reconciled_logs),
            validation_errors=validation_errors,
        )

    # Maintain backward compatibility for any direct call
    async def ingest_csv(
        self,
        file: UploadFile,
        batch_id: str = "default",
        column_mappings: str | dict | None = None,
    ) -> BankUploadResponse:
        return await self.ingest_statement(file, batch_id=batch_id, column_mappings=column_mappings)
