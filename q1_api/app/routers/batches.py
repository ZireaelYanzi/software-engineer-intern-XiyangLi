"""Batch endpoints: CSV import, batch summary, case listing, and OCR processing."""
import sqlite3

from fastapi import APIRouter, Depends, File, HTTPException, Query, Request, UploadFile

from .. import repository
from ..csv_import import CsvFormatError, parse_applications
from ..db import get_db
from ..schemas import BatchOut, CasePage
from ..state_machine import Status

router = APIRouter(prefix="/api/batches", tags=["batches"])


@router.post("", status_code=201, response_model=BatchOut)
def create_batch(
    request: Request,
    file: UploadFile = File(..., description="Application CSV (multipart field 'file')"),
    conn: sqlite3.Connection = Depends(get_db),
):
    limit = request.app.state.settings.max_upload_bytes
    content = file.file.read(limit + 1)
    if len(content) > limit:
        raise HTTPException(413, f"file is larger than the {limit}-byte limit")
    try:
        result = parse_applications(content)
    except CsvFormatError as exc:
        raise HTTPException(422, f"cannot import file: {exc}") from None
    if not result.accepted and not result.rejected:
        raise HTTPException(422, "cannot import file: it has a header but no data rows")

    batch_id = repository.create_batch(conn, file.filename or "upload.csv", result)
    return repository.get_batch(conn, batch_id)


@router.get("/{batch_id}", response_model=BatchOut)
def get_batch(batch_id: int, request: Request, conn: sqlite3.Connection = Depends(get_db)):
    return _batch_view(request, conn, batch_id)


@router.post("/{batch_id}/process", status_code=202, response_model=BatchOut)
def process_batch(
    batch_id: int,
    request: Request,
    retry_failed: bool = Query(False, description="Also re-queue OCR failures other than unreadable scans"),
    conn: sqlite3.Connection = Depends(get_db),
):
    """Start OCR for the batch's pending cases in the background and return immediately.

    If a run for this batch is already in progress, returns its progress without starting another.
    """
    repository.get_batch(conn, batch_id)  # raises NotFound
    processor = request.app.state.ocr
    if not processor.is_running(batch_id):
        if retry_failed:
            repository.requeue_retryable(conn, batch_id)
        processor.start(batch_id, request.app.state.http_transport)
    return _batch_view(request, conn, batch_id)


def _batch_view(request: Request, conn: sqlite3.Connection, batch_id: int) -> dict:
    return {**repository.get_batch(conn, batch_id), "processing": request.app.state.ocr.is_running(batch_id)}


@router.get("/{batch_id}/cases", response_model=CasePage)
def list_cases(
    batch_id: int,
    status: Status | None = None,
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    conn: sqlite3.Connection = Depends(get_db),
):
    total, items = repository.list_cases(conn, batch_id, status, page, page_size)
    return {"batch_id": batch_id, "page": page, "page_size": page_size, "total": total, "items": items}
