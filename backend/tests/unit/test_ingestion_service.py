"""Unit tests for Bank Ingestion Service."""

import io

import pytest
from fastapi import HTTPException, UploadFile
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.main import app
from app.repositories.bank_repo import BankRepository
from app.services.ingestion import IngestionService


@pytest.mark.asyncio
async def test_ingestion_service_hdfc_csv(db_session: AsyncSession):
    service = IngestionService(db_session)

    csv_content = (
        b"Date,Chq/Ref No.,Narration,Deposit Amt.,Withdrawal Amt.\n"
        b"24/08/2026,CMS002938491801,CMS/002938491801/HDFC/RAZORPAY,98200.00,0.00\n"
        b"24/08/2026,CMS002938491802,CMS/002938491802/HDFC/RAZORPAY,45000.00,0.00\n"
    )

    file = UploadFile(
        filename="hdfc_statement.csv",
        file=io.BytesIO(csv_content),
        headers={"content-type": "text/csv"},
    )

    resp = await service.ingest_csv(file, batch_id="test_ingest_batch")
    assert resp.total_rows_parsed == 2
    assert resp.inserted_count == 2
    assert resp.duplicate_count == 0

    # Re-upload same file to verify idempotency (0 new inserts, 2 duplicates)
    file2 = UploadFile(
        filename="hdfc_statement.csv",
        file=io.BytesIO(csv_content),
        headers={"content-type": "text/csv"},
    )
    resp2 = await service.ingest_csv(file2, batch_id="test_ingest_batch")
    assert resp2.total_rows_parsed == 2
    assert resp2.inserted_count == 0
    assert resp2.duplicate_count == 2


@pytest.mark.asyncio
async def test_ingestion_service_custom_column_mappings_json(db_session: AsyncSession):
    import json

    service = IngestionService(db_session)

    csv_content = (
        b"Federal Bank Corporate Statement\n"
        b"Account 9876543210\n"
        b"\n"
        b"Value Date,Particulars,Instrument Id,Deposit,Withdrawal,Balance\n"
        b"24-08-2026,RAZORPAY SETTLEMENT BANGALORE,CMS002938491899,92500.00,0.00,192500.00\n"
    )

    file = UploadFile(
        filename="federal_custom_statement.csv",
        file=io.BytesIO(csv_content),
        headers={"content-type": "text/csv"},
    )

    mappings_json = json.dumps(
        {
            "date": "Value Date",
            "narration": "Particulars",
            "ref": "Instrument Id",
            "amount": "Deposit",
        }
    )

    resp = await service.ingest_statement(file, batch_id="test_custom_batch", column_mappings=mappings_json)
    assert resp.total_rows_parsed == 1
    assert resp.inserted_count == 1


@pytest.mark.asyncio
async def test_ingestion_enforces_max_csv_rows_before_db_writes(db_session: AsyncSession, monkeypatch):
    monkeypatch.setattr(settings, "MAX_CSV_ROWS", 3)
    service = IngestionService(db_session)

    header = b"Bank Statement\nDate,Chq/Ref No.,Narration,Deposit Amt.,Withdrawal Amt.\n"
    ok_rows = b"".join(f"24/08/2026,CMS00000000010{i},CMS/10{i}/HDFC,1000.00,0.00\n".encode() for i in range(1, 4))
    ok_file = UploadFile(filename="ok_3.csv", file=io.BytesIO(header + ok_rows), headers={"content-type": "text/csv"})
    ok_resp = await service.ingest_csv(ok_file, batch_id="limit_ok_batch")
    assert ok_resp.total_rows_parsed == 3
    assert ok_resp.inserted_count == 3

    too_many_rows = ok_rows + b"24/08/2026,CMS000000000104,CMS/104/HDFC,1000.00,0.00\n"
    bad_file = UploadFile(
        filename="too_many_4.csv",
        file=io.BytesIO(header + too_many_rows),
        headers={"content-type": "text/csv"},
    )
    with pytest.raises(HTTPException) as exc_info:
        await service.ingest_csv(bad_file, batch_id="limit_reject_batch")

    assert exc_info.value.status_code == 413
    assert isinstance(exc_info.value.detail, dict)
    assert exc_info.value.detail["code"] == "CSV_ROW_LIMIT_EXCEEDED"
    assert exc_info.value.detail["details"] == {"max_rows": 3}
    assert await BankRepository(db_session).get_all_by_batch("limit_reject_batch") == []


@pytest.mark.asyncio
async def test_ingestion_streams_chunks_without_full_read_and_rejects_oversized_bytes(
    db_session: AsyncSession,
    monkeypatch,
):
    monkeypatch.setattr(settings, "MAX_CSV_UPLOAD_MB", 1)
    service = IngestionService(db_session)

    header = b"Date,Chq/Ref No.,Narration,Deposit Amt.,Withdrawal Amt.\n"
    row_bytes = b"24/08/2026,CMS002938491801,CMS/002938491801/HDFC/RAZORPAY,98200.00,0.00\n"
    oversized = header + row_bytes * ((1024 * 1024 // len(row_bytes)) + 50)
    upload = UploadFile(
        filename="oversized.csv",
        file=io.BytesIO(oversized),
        headers={"content-type": "text/csv"},
    )

    read_sizes: list[int] = []
    orig_read = upload.read

    async def tracked_read(size: int = -1) -> bytes:
        read_sizes.append(size)
        return await orig_read(size)

    monkeypatch.setattr(upload, "read", tracked_read)

    with pytest.raises(HTTPException) as exc_info:
        await service.ingest_csv(upload, batch_id="size_reject_batch")

    assert exc_info.value.status_code == 413
    assert all(sz > 0 and sz <= 64 * 1024 for sz in read_sizes)


@pytest.mark.asyncio
async def test_bank_upload_endpoint_returns_413_envelope_when_row_limit_exceeded(
    db_session: AsyncSession,
    monkeypatch,
):
    monkeypatch.setattr(settings, "MAX_CSV_ROWS", 2)
    csv_content = (
        b"Date,Chq/Ref No.,Narration,Deposit Amt.,Withdrawal Amt.\n"
        b"24/08/2026,CMS002938491801,CMS/002938491801/HDFC,100.00,0.00\n"
        b"24/08/2026,CMS002938491802,CMS/002938491802/HDFC,200.00,0.00\n"
        b"24/08/2026,CMS002938491803,CMS/002938491803/HDFC,300.00,0.00\n"
    )

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.post(
            "/api/v1/bank/upload",
            data={"batch_id": "endpoint_limit_batch"},
            files={"file": ("over_limit.csv", io.BytesIO(csv_content), "text/csv")},
        )

    assert resp.status_code == 413
    body = resp.json()
    assert body["success"] is False
    assert body["data"] is None
    assert body["error"]["code"] == "CSV_ROW_LIMIT_EXCEEDED"
    assert body["error"]["details"] == {"max_rows": 2}


@pytest.mark.asyncio
async def test_ingestion_extension_precedence_with_mismatched_mime_types(
    db_session: AsyncSession,
    monkeypatch,
):
    from datetime import UTC, datetime
    from decimal import Decimal

    from app.utils.pdf_parser import BankPdfParser

    service = IngestionService(db_session)

    # 1. .csv filename paired with application/pdf must still parse as CSV, not PDF
    csv_content = (
        b"Date,Chq/Ref No.,Narration,Deposit Amt.,Withdrawal Amt.\n"
        b"24/08/2026,CMS002938491901,CMS/002938491901/HDFC/RAZORPAY,12500.00,0.00\n"
    )
    csv_as_pdf_mime = UploadFile(
        filename="statement.csv",
        file=io.BytesIO(csv_content),
        headers={"content-type": "application/pdf"},
    )
    csv_resp = await service.ingest_statement(csv_as_pdf_mime, batch_id="csv_pdf_mime_batch")
    assert csv_resp.total_rows_parsed == 1
    assert csv_resp.inserted_count == 1

    # 2. .pdf filename paired with text/csv must still route to PDF parser
    pdf_calls: list[bytes] = []

    def fake_parse_pdf(contents: bytes, password: str | None = None):
        pdf_calls.append(contents)
        return [
            {
                "row_index": 1,
                "row_hash": "pdf-hash-001",
                "date": datetime(2026, 8, 24, tzinfo=UTC),
                "amount": Decimal("5000.00"),
                "direction": "CREDIT",
                "utr": "CMS002938491902",
                "description": "PDF SETTLEMENT",
            }
        ]

    monkeypatch.setattr(BankPdfParser, "parse_pdf", fake_parse_pdf)
    pdf_as_csv_mime = UploadFile(
        filename="statement.pdf",
        file=io.BytesIO(b"%PDF-1.4 dummy"),
        headers={"content-type": "text/csv"},
    )
    pdf_resp = await service.ingest_statement(pdf_as_csv_mime, batch_id="pdf_csv_mime_batch")
    assert pdf_calls == [b"%PDF-1.4 dummy"]
    assert pdf_resp.total_rows_parsed == 1
    assert pdf_resp.inserted_count == 1


@pytest.mark.asyncio
async def test_ingestion_preserves_mime_fallback_when_filename_missing_or_extensionless(
    db_session: AsyncSession,
    monkeypatch,
):
    from datetime import UTC, datetime
    from decimal import Decimal

    from app.utils.pdf_parser import BankPdfParser

    service = IngestionService(db_session)
    pdf_calls: list[tuple[bytes, str]] = []

    def fake_parse_pdf(contents: bytes, password: str | None = None):
        utr = f"CMS00293849200{len(pdf_calls) + 1}"
        pdf_calls.append((contents, utr))
        return [
            {
                "row_index": 1,
                "row_hash": f"pdf-mime-fallback-{len(pdf_calls)}",
                "date": datetime(2026, 8, 24, tzinfo=UTC),
                "amount": Decimal("7500.00"),
                "direction": "CREDIT",
                "utr": utr,
                "description": "PDF MIME FALLBACK",
            }
        ]

    monkeypatch.setattr(BankPdfParser, "parse_pdf", fake_parse_pdf)

    # 1. Missing filename (None) with application/pdf must route to PDF parser
    pdf_no_name = UploadFile(
        filename=None,
        file=io.BytesIO(b"%PDF-1.4 none"),
        headers={"content-type": "application/pdf"},
    )
    resp_none = await service.ingest_statement(pdf_no_name, batch_id="mime_pdf_none_batch")
    assert resp_none.filename == "statement.csv"
    assert resp_none.total_rows_parsed == 1
    assert resp_none.inserted_count == 1

    # 2. Empty filename ("") with parameterized PDF MIME must route to PDF parser
    pdf_empty_name = UploadFile(
        filename="",
        file=io.BytesIO(b"%PDF-1.4 empty"),
        headers={"content-type": "application/pdf; charset=binary"},
    )
    resp_empty = await service.ingest_statement(pdf_empty_name, batch_id="mime_pdf_empty_batch")
    assert resp_empty.filename == "statement.csv"
    assert resp_empty.total_rows_parsed == 1
    assert resp_empty.inserted_count == 1

    # 3. Extensionless filename with application/pdf must route to PDF parser
    pdf_no_ext = UploadFile(
        filename="statement",
        file=io.BytesIO(b"%PDF-1.4 noext"),
        headers={"content-type": "application/pdf"},
    )
    resp_no_ext = await service.ingest_statement(pdf_no_ext, batch_id="mime_pdf_noext_batch")
    assert resp_no_ext.filename == "statement"
    assert resp_no_ext.total_rows_parsed == 1
    assert resp_no_ext.inserted_count == 1
    assert [payload for payload, _ in pdf_calls] == [
        b"%PDF-1.4 none",
        b"%PDF-1.4 empty",
        b"%PDF-1.4 noext",
    ]

    # 4. Missing filename with text/csv still streams in <=64 KiB chunks and keeps display fallback
    csv_content = (
        b"Date,Chq/Ref No.,Narration,Deposit Amt.,Withdrawal Amt.\n"
        b"24/08/2026,CMS002938492010,CMS/002938492010/HDFC/RAZORPAY,3200.00,0.00\n"
    )
    csv_no_name = UploadFile(
        filename=None,
        file=io.BytesIO(csv_content),
        headers={"content-type": "text/csv"},
    )
    read_sizes: list[int] = []
    orig_read = csv_no_name.read

    async def tracked_read(size: int = -1) -> bytes:
        read_sizes.append(size)
        return await orig_read(size)

    monkeypatch.setattr(csv_no_name, "read", tracked_read)
    csv_resp = await service.ingest_statement(csv_no_name, batch_id="mime_csv_none_batch")
    assert csv_resp.filename == "statement.csv"
    assert csv_resp.total_rows_parsed == 1
    assert csv_resp.inserted_count == 1
    assert read_sizes and all(0 < sz <= 64 * 1024 for sz in read_sizes)

    # 5. Missing filename with text/csv still enforces MAX_CSV_ROWS before DB writes
    monkeypatch.setattr(settings, "MAX_CSV_ROWS", 1)
    two_row_csv = (
        b"Date,Chq/Ref No.,Narration,Deposit Amt.,Withdrawal Amt.\n"
        b"24/08/2026,CMS002938492011,TX 1,100.00,0.00\n"
        b"24/08/2026,CMS002938492012,TX 2,200.00,0.00\n"
    )
    csv_over_limit = UploadFile(
        filename=None,
        file=io.BytesIO(two_row_csv),
        headers={"content-type": "text/csv"},
    )
    with pytest.raises(HTTPException) as limit_exc:
        await service.ingest_statement(csv_over_limit, batch_id="mime_csv_limit_batch")
    assert limit_exc.value.status_code == 413
    assert limit_exc.value.detail["code"] == "CSV_ROW_LIMIT_EXCEEDED"
    assert await BankRepository(db_session).get_all_by_batch("mime_csv_limit_batch") == []

    # 6. Missing/unexpected MIME metadata without an extension is rejected with HTTP 400
    for bad_name, bad_headers, expected_name in (
        (None, {}, "statement.csv"),
        ("", {"content-type": "image/png"}, "statement.csv"),
        ("statement", {"content-type": "application/json"}, "statement"),
    ):
        bad_upload = UploadFile(filename=bad_name, file=io.BytesIO(b"data"), headers=bad_headers)
        with pytest.raises(HTTPException) as bad_exc:
            await service.ingest_statement(bad_upload, batch_id="mime_reject_batch")
        assert bad_exc.value.status_code == 400
        assert f"'{expected_name}'" in bad_exc.value.detail
