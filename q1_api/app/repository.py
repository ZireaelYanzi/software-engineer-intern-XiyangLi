"""Database reads and writes for batches and cases.

This is the "repository" layer: every SQL statement for batches and cases lives
here, so the API endpoints in routers/ never contain SQL themselves.

Two habits used throughout:
- Values are passed with `?` placeholders, never pasted into the SQL string.
  sqlite3 sends them separately, so input such as "1; DROP TABLE cases" is
  treated as plain data (this prevents SQL injection).
- `with conn:` wraps writes in a transaction: if anything inside fails, every
  change inside is undone, so the database never holds half of an operation.
"""
import json
import sqlite3
from datetime import datetime, timezone

from .csv_import import ImportResult
from .state_machine import Action, InvalidTransition, Status, next_status


class NotFound(Exception):
    """The requested batch or case does not exist. main.py turns it into HTTP 404."""


def utc_now() -> str:
    """Current time in UTC as ISO 8601 text, such as 2026-11-28T11:10:46+00:00."""
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def create_batch(conn: sqlite3.Connection, filename: str, result: ImportResult) -> int:
    """Store the batch and its accepted cases in one transaction, and return the new batch id."""
    now = utc_now()
    with conn:
        cur = conn.execute(
            "INSERT INTO batches (filename, created_at, accepted_count, rejected_count, rejected_rows)"
            " VALUES (?, ?, ?, ?, ?)",
            # rejected_rows is a list of dicts; SQLite stores it as JSON text.
            (filename, now, len(result.accepted), len(result.rejected), json.dumps(result.rejected)),
        )
        batch_id = cur.lastrowid  # the id SQLite just assigned to the new batch
        # executemany runs the same INSERT once per accepted row: one new case per applicant,
        # each starting in the `pending` status.
        conn.executemany(
            "INSERT INTO cases (batch_id, row_number, case_ref, applicant_name, id_number, dob,"
            " issue_date, image_ref, status, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (batch_id, r["row"], r["case_ref"], r["applicant_name"], r["id_number"], r["dob"],
                 r["issue_date"], r["image_ref"], Status.PENDING.value, now, now)
                for r in result.accepted
            ],
        )
    return batch_id


def get_batch(conn: sqlite3.Connection, batch_id: int) -> dict:
    """Return a batch's summary: file counts, cases per status, and the rejected rows."""
    row = conn.execute("SELECT * FROM batches WHERE id = ?", (batch_id,)).fetchone()
    if row is None:
        raise NotFound(f"batch {batch_id} not found")

    # Start every status at 0 so the response always has all 8 keys,
    # then fill in the real counts. GROUP BY gives one (status, count) row per status present.
    counts = {s.value: 0 for s in Status}
    for status, n in conn.execute(
        "SELECT status, COUNT(*) FROM cases WHERE batch_id = ? GROUP BY status", (batch_id,)
    ):
        counts[status] = n

    return {
        "id": row["id"],
        "filename": row["filename"],
        "created_at": row["created_at"],
        "total_rows": row["accepted_count"] + row["rejected_count"],
        "accepted_count": row["accepted_count"],
        "rejected_count": row["rejected_count"],
        "status_counts": counts,
        "rejected_rows": json.loads(row["rejected_rows"]),  # JSON text back to a list
    }


def list_cases(
    conn: sqlite3.Connection, batch_id: int, status: Status | None, page: int, page_size: int
) -> tuple[int, list[dict]]:
    """Return (total matching cases, cases on the requested page) in file order."""
    # Check the batch exists, so an unknown batch is a 404 rather than an empty list.
    if conn.execute("SELECT 1 FROM batches WHERE id = ?", (batch_id,)).fetchone() is None:
        raise NotFound(f"batch {batch_id} not found")

    # Build the WHERE clause: always filter by batch, and by status only if one was given.
    # The SQL text only ever gains fixed "?" placeholders; the values go in `params`.
    where, params = "batch_id = ?", [batch_id]
    if status is not None:
        where += " AND status = ?"
        params.append(status.value)

    total = conn.execute(f"SELECT COUNT(*) FROM cases WHERE {where}", params).fetchone()[0]
    # Paging: LIMIT is how many rows to return, OFFSET how many to skip.
    # With page_size 20: page 1 skips 0, page 2 skips 20, page 3 skips 40.
    rows = conn.execute(
        f"SELECT * FROM cases WHERE {where} ORDER BY row_number LIMIT ? OFFSET ?",
        [*params, page_size, (page - 1) * page_size],
    ).fetchall()
    return total, [_case(r) for r in rows]


def get_case(conn: sqlite3.Connection, case_id: int) -> dict:
    row = conn.execute("SELECT * FROM cases WHERE id = ?", (case_id,)).fetchone()
    if row is None:
        raise NotFound(f"case {case_id} not found")
    return _case(row)


def _case(row: sqlite3.Row) -> dict:
    """Turn a database row into a dict, decoding the JSON ocr_fields column."""
    case = dict(row)
    case["ocr_fields"] = json.loads(case["ocr_fields"]) if case["ocr_fields"] else None
    return case


def pending_cases(conn: sqlite3.Connection, batch_id: int) -> list[dict]:
    """The cases an OCR run should process: every `pending` case in the batch, in file order."""
    rows = conn.execute(
        "SELECT * FROM cases WHERE batch_id = ? AND status = ? ORDER BY row_number",
        (batch_id, Status.PENDING.value),
    ).fetchall()
    return [_case(r) for r in rows]


def requeue_retryable(conn: sqlite3.Connection, batch_id: int) -> int:
    """Move OCR failures that a new attempt could fix back to pending. Unreadable scans stay failed.

    Returns how many cases were re-queued.
    """
    ids = [r[0] for r in conn.execute(
        "SELECT id FROM cases WHERE batch_id = ? AND status = ? AND ocr_retryable = 1",
        (batch_id, Status.OCR_FAILED.value),
    )]
    for case_id in ids:
        # Through the state machine like every other change; the old failure is cleared.
        transition_case(conn, case_id, Action.OCR_RETRY, ocr_error=None, ocr_retryable=None)
    return len(ids)


def transition_case(conn: sqlite3.Connection, case_id: int, action: Action, **changes) -> dict:
    """Apply `action` to a case through the state machine and return the updated case.

    `changes` sets other columns in the same UPDATE, such as the OCR result.
    The UPDATE only matches if the status is still the one we validated against,
    so two concurrent writers cannot both apply a transition from the same status.

    Example of the race this prevents: reviewers A and B both load an ocr_done
    case. A approves first, so the case becomes stage1_approved. B's reject then
    runs `UPDATE ... WHERE status = 'ocr_done'`, matches 0 rows, and B gets a 409
    instead of overwriting A's decision.
    """
    # 1. Read the current status.
    case = get_case(conn, case_id)
    current = Status(case["status"])
    # 2. Ask the state machine whether the action is allowed (raises InvalidTransition if not).
    new = next_status(current, action)
    # 3. Build "SET status = ?, updated_at = ?, <other columns> = ?".
    # Column names come from keyword arguments in this codebase, never from request data.
    columns = {"status": new.value, "updated_at": utc_now(), **changes}
    assignments = ", ".join(f"{name} = ?" for name in columns)
    with conn:
        # 4. Compare-and-set: write only if the status is still the one read in step 1.
        cur = conn.execute(
            f"UPDATE cases SET {assignments} WHERE id = ? AND status = ?",
            [*columns.values(), case_id, current.value],
        )
    # rowcount is how many rows the UPDATE changed. 0 means another request
    # changed the status between steps 1 and 4.
    if cur.rowcount != 1:
        fresh = Status(get_case(conn, case_id)["status"])
        next_status(fresh, action)  # raises with the specific reason for the new status
        raise InvalidTransition(fresh, action, "case was changed by another request; retry")
    return get_case(conn, case_id)
