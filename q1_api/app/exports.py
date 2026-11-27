"""Export stage-2-approved cases to CSV and deliver each export to account opening.

An export is created once, in one transaction: its file bytes, file name, and
idempotency key are stored, and its cases move to `exported`. Delivery reads
those stored values on every attempt, so retries (including a later manual
re-delivery) send the same bytes under the same key, and the account-opening
service ingests the export at most once.
"""
import csv
import hashlib
import io
import json
import sqlite3
from datetime import datetime, timezone

import httpx

from . import repository
from .config import Settings
from .db import immediate_transaction
from .http_retry import error_message, post_with_retries
from .state_machine import Action, Status, next_status

EXPORT_COLUMNS = (
    "case_ref", "applicant_name", "id_number", "dob", "issue_date", "image_ref",
    "ocr_full_name", "ocr_id_number", "ocr_dob", "ocr_issue_date", "ocr_confidence",
)


class NothingToExport(Exception):
    """The batch has no stage2_approved cases that are not already exported."""


def create_export(conn: sqlite3.Connection, batch_id: int) -> int:
    repository.get_batch(conn, batch_id)  # raises NotFound
    now = datetime.now(timezone.utc)
    # The write lock is held from the SELECT to the commit, so a concurrent export
    # cannot pick up the same cases.
    with immediate_transaction(conn):
        rows = conn.execute(
            "SELECT * FROM cases WHERE batch_id = ? AND status = ? ORDER BY row_number",
            (batch_id, Status.STAGE2_APPROVED.value),
        ).fetchall()
        if not rows:
            raise NothingToExport(f"batch {batch_id} has no new stage2_approved cases to export")
        new_status = next_status(Status.STAGE2_APPROVED, Action.EXPORT)

        sequence = conn.execute("SELECT COUNT(*) FROM exports WHERE batch_id = ?", (batch_id,)).fetchone()[0] + 1
        file_name = f"EXPORT-B{batch_id:04d}-{sequence:03d}-{now:%Y%m%dT%H%M%SZ}.csv"
        content = _csv_bytes(rows)
        export_id = conn.execute(
            "INSERT INTO exports (batch_id, file_name, idempotency_key, sha256, case_count, content,"
            " created_at, delivery_status) VALUES (?, ?, ?, ?, ?, ?, ?, 'pending')",
            (batch_id, file_name, file_name.removesuffix(".csv"), hashlib.sha256(content).hexdigest(),
             len(rows), content, now.isoformat(timespec="seconds")),
        ).lastrowid

        ids = [r["id"] for r in rows]
        conn.execute(
            f"UPDATE cases SET status = ?, export_id = ?, updated_at = ? WHERE id IN ({', '.join('?' * len(ids))})",
            [new_status.value, export_id, repository.utc_now(), *ids],
        )
    return export_id


def _csv_bytes(rows: list[sqlite3.Row]) -> bytes:
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(EXPORT_COLUMNS)
    for r in rows:
        ocr = json.loads(r["ocr_fields"])
        writer.writerow([
            r["case_ref"], r["applicant_name"], r["id_number"], r["dob"], r["issue_date"], r["image_ref"],
            ocr["full_name"], ocr["id_number"], ocr["dob"], ocr["issue_date"], ocr["confidence"],
        ])
    return buffer.getvalue().encode()


def get_export(conn: sqlite3.Connection, export_id: int) -> dict:
    row = conn.execute("SELECT * FROM exports WHERE id = ?", (export_id,)).fetchone()
    if row is None:
        raise repository.NotFound(f"export {export_id} not found")
    export = dict(row)
    export["receipt"] = json.loads(export["receipt"]) if export["receipt"] else None
    return export


def deliver_export(
    conn: sqlite3.Connection, export_id: int, settings: Settings, transport: httpx.BaseTransport | None = None
) -> dict:
    """Send the export to the account-opening service unless it already has a receipt."""
    export = get_export(conn, export_id)
    if export["delivery_status"] == "delivered":
        return export

    outcome = post_with_retries(
        settings.onboarding_url,
        settings.onboarding_retry,
        label=f"delivery export={export['file_name']}",
        transport=transport,
        content=export["content"],
        headers={
            "Idempotency-Key": export["idempotency_key"],
            "X-File-Name": export["file_name"],
            "Content-Type": "text/csv",
        },
    )
    status, receipt, error = _interpret(outcome.response, outcome.attempts, outcome.last_error, export["sha256"])
    with conn:
        conn.execute(
            "UPDATE exports SET delivery_status = ?, delivery_attempts = delivery_attempts + ?,"
            " last_error = ?, receipt = COALESCE(?, receipt), delivered_at = ? WHERE id = ?",
            (status, outcome.attempts, error, json.dumps(receipt) if receipt else None,
             repository.utc_now() if status == "delivered" else None, export_id),
        )
    return get_export(conn, export_id)


def _interpret(response: httpx.Response | None, attempts: int, last_error: str, sha256: str):
    """Return (delivery_status, receipt, error) for the final delivery response."""
    if response is None:
        return "failed", None, f"no receipt after {attempts} attempts; last error: {last_error}"
    if response.status_code != 200:
        return "failed", None, f"rejected (HTTP {response.status_code}): {error_message(response)}"
    try:
        receipt = response.json()
    except ValueError:
        receipt = None
    if not isinstance(receipt, dict) or "delivery_id" not in receipt:
        return "failed", None, "HTTP 200 without a delivery receipt"
    if receipt.get("sha256") != sha256:
        # The service deduplicates on the key alone, so a different file under a reused key gets the old receipt.
        return "failed", receipt, "receipt sha256 does not match this export; the key belongs to another file"
    return "delivered", receipt, None
