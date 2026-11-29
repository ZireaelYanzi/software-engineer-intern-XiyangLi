"""Export endpoints: create and deliver an export, inspect it, download it, re-deliver it.

The logic lives in app/exports.py; these functions only map HTTP requests to it.
"""
import sqlite3

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import Response

from .. import exports
from ..db import get_db
from ..schemas import ExportOut

# No prefix: the paths below sit under two different prefixes (/api/batches and /api/exports).
router = APIRouter(tags=["exports"])


@router.post(
    "/api/batches/{batch_id}/export",
    status_code=201,
    response_model=ExportOut,
    responses={409: {"description": "No new stage2_approved cases to export"}},
)
def export_batch(batch_id: int, request: Request, conn: sqlite3.Connection = Depends(get_db)):
    """Create an export of the batch's newly stage-2-approved cases and deliver it in the same request."""
    try:
        export_id = exports.create_export(conn, batch_id)
    except exports.NothingToExport as exc:
        raise HTTPException(409, str(exc)) from None
    # The export is already committed at this point. If delivery fails, the export
    # still exists with delivery_status "failed" and can be re-delivered later.
    return _deliver(request, conn, export_id)


@router.get("/api/exports/{export_id}", response_model=ExportOut)
def get_export(export_id: int, conn: sqlite3.Connection = Depends(get_db)):
    """Delivery status, attempts, last error, and receipt of one export."""
    return exports.get_export(conn, export_id)


@router.get("/api/exports/{export_id}/file", response_class=Response)
def download_export(export_id: int, conn: sqlite3.Connection = Depends(get_db)):
    """Download the exact CSV bytes that are (or were) sent to account opening."""
    export = exports.get_export(conn, export_id)
    return Response(
        export["content"],
        media_type="text/csv",
        # "attachment" tells a browser to save the file under this name instead of showing it.
        headers={"Content-Disposition": f'attachment; filename="{export["file_name"]}"'},
    )


@router.post("/api/exports/{export_id}/deliver", response_model=ExportOut)
def redeliver_export(export_id: int, request: Request, conn: sqlite3.Connection = Depends(get_db)):
    """Retry a failed or interrupted delivery with the export's original idempotency key."""
    return _deliver(request, conn, export_id)


def _deliver(request: Request, conn: sqlite3.Connection, export_id: int) -> dict:
    state = request.app.state
    # http_transport is None in production (real network) and a fake in tests.
    return exports.deliver_export(conn, export_id, state.settings, state.http_transport)
