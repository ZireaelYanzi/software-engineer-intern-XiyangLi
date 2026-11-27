"""Export endpoints: create and deliver an export, inspect it, download it, re-deliver it."""
import sqlite3

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import Response

from .. import exports
from ..db import get_db
from ..schemas import ExportOut

router = APIRouter(tags=["exports"])


@router.post(
    "/api/batches/{batch_id}/export",
    status_code=201,
    response_model=ExportOut,
    responses={409: {"description": "No new stage2_approved cases to export"}},
)
def export_batch(batch_id: int, request: Request, conn: sqlite3.Connection = Depends(get_db)):
    try:
        export_id = exports.create_export(conn, batch_id)
    except exports.NothingToExport as exc:
        raise HTTPException(409, str(exc)) from None
    return _deliver(request, conn, export_id)


@router.get("/api/exports/{export_id}", response_model=ExportOut)
def get_export(export_id: int, conn: sqlite3.Connection = Depends(get_db)):
    return exports.get_export(conn, export_id)


@router.get("/api/exports/{export_id}/file", response_class=Response)
def download_export(export_id: int, conn: sqlite3.Connection = Depends(get_db)):
    export = exports.get_export(conn, export_id)
    return Response(
        export["content"],
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{export["file_name"]}"'},
    )


@router.post("/api/exports/{export_id}/deliver", response_model=ExportOut)
def redeliver_export(export_id: int, request: Request, conn: sqlite3.Connection = Depends(get_db)):
    """Retry a failed or interrupted delivery with the export's original idempotency key."""
    return _deliver(request, conn, export_id)


def _deliver(request: Request, conn: sqlite3.Connection, export_id: int) -> dict:
    state = request.app.state
    return exports.deliver_export(conn, export_id, state.settings, state.http_transport)
