"""Batch endpoints: CSV import, batch summary, and case listing."""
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
def get_batch(batch_id: int, conn: sqlite3.Connection = Depends(get_db)):
    return repository.get_batch(conn, batch_id)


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
