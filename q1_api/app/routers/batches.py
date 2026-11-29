"""Batch endpoints: CSV import, batch summary, case listing, and OCR processing.

A "batch" is one uploaded CSV file. Paths such as /api/batches/{batch_id} are
URL templates: {batch_id} is filled in by the caller (for example
/api/batches/2), and FastAPI passes 2 to the function's `batch_id` argument.
"""
import sqlite3

from fastapi import APIRouter, Depends, File, HTTPException, Query, Request, UploadFile

from .. import repository
from ..csv_import import CsvFormatError, parse_applications
from ..db import get_db
from ..schemas import BatchOut, CasePage
from ..state_machine import Status

# Every path below starts with this prefix; "" below means exactly /api/batches.
router = APIRouter(prefix="/api/batches", tags=["batches"])


@router.post("", status_code=201, response_model=BatchOut)
def create_batch(
    request: Request,
    file: UploadFile = File(..., description="Application CSV (multipart field 'file')"),
    conn: sqlite3.Connection = Depends(get_db),
):
    """Upload a CSV: validate every row, store the batch, and return its summary (201 Created)."""
    limit = request.app.state.settings.max_upload_bytes
    # Read at most one byte more than the limit. Getting that extra byte proves the
    # file is too large, without reading a huge upload into memory.
    content = file.file.read(limit + 1)
    if len(content) > limit:
        raise HTTPException(413, f"file is larger than the {limit}-byte limit")  # 413 Payload Too Large
    try:
        result = parse_applications(content)
    except CsvFormatError as exc:
        # 422 Unprocessable Content: the file arrived but cannot be read as an application CSV.
        raise HTTPException(422, f"cannot import file: {exc}") from None
    if not result.accepted and not result.rejected:
        raise HTTPException(422, "cannot import file: it has a header but no data rows")

    batch_id = repository.create_batch(conn, file.filename or "upload.csv", result)
    return repository.get_batch(conn, batch_id)


@router.get("/{batch_id}", response_model=BatchOut)
def get_batch(batch_id: int, request: Request, conn: sqlite3.Connection = Depends(get_db)):
    """Batch summary and progress. Staff poll this while OCR runs."""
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
    # 202 Accepted means "the work has started, but is not finished". OCR for a
    # batch can take minutes, so the request does not wait for it; the caller
    # polls GET /api/batches/{id} until `processing` is false.
    repository.get_batch(conn, batch_id)  # raises NotFound
    processor = request.app.state.ocr
    if not processor.is_running(batch_id):
        if retry_failed:
            repository.requeue_retryable(conn, batch_id)
        processor.start(batch_id, request.app.state.http_transport)
    return _batch_view(request, conn, batch_id)


def _batch_view(request: Request, conn: sqlite3.Connection, batch_id: int) -> dict:
    """The batch summary plus whether an OCR run is in progress (known only to this process)."""
    return {**repository.get_batch(conn, batch_id), "processing": request.app.state.ocr.is_running(batch_id)}


@router.get("/{batch_id}/cases", response_model=CasePage)
def list_cases(
    batch_id: int,
    status: Status | None = None,  # optional ?status=ocr_done; an unknown status gives 422
    page: int = Query(1, ge=1),  # ge=1: page must be >= 1
    page_size: int = Query(20, ge=1, le=100),  # between 1 and 100
    conn: sqlite3.Connection = Depends(get_db),
):
    """One page of the batch's cases in file order, optionally filtered by status."""
    total, items = repository.list_cases(conn, batch_id, status, page, page_size)
    return {"batch_id": batch_id, "page": page, "page_size": page_size, "total": total, "items": items}
