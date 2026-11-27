"""Database reads and writes for batches and cases."""
import json
import sqlite3
from datetime import datetime, timezone

from .csv_import import ImportResult
from .state_machine import Action, InvalidTransition, Status, next_status


class NotFound(Exception):
    """The requested batch or case does not exist."""


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def create_batch(conn: sqlite3.Connection, filename: str, result: ImportResult) -> int:
    """Store the batch and its accepted cases in one transaction."""
    now = utc_now()
    with conn:
        cur = conn.execute(
            "INSERT INTO batches (filename, created_at, accepted_count, rejected_count, rejected_rows)"
            " VALUES (?, ?, ?, ?, ?)",
            (filename, now, len(result.accepted), len(result.rejected), json.dumps(result.rejected)),
        )
        batch_id = cur.lastrowid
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
    row = conn.execute("SELECT * FROM batches WHERE id = ?", (batch_id,)).fetchone()
    if row is None:
        raise NotFound(f"batch {batch_id} not found")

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
        "rejected_rows": json.loads(row["rejected_rows"]),
    }


def list_cases(
    conn: sqlite3.Connection, batch_id: int, status: Status | None, page: int, page_size: int
) -> tuple[int, list[dict]]:
    """Return (total matching cases, cases on the requested page) in file order."""
    if conn.execute("SELECT 1 FROM batches WHERE id = ?", (batch_id,)).fetchone() is None:
        raise NotFound(f"batch {batch_id} not found")

    where, params = "batch_id = ?", [batch_id]
    if status is not None:
        where += " AND status = ?"
        params.append(status.value)

    total = conn.execute(f"SELECT COUNT(*) FROM cases WHERE {where}", params).fetchone()[0]
    rows = conn.execute(
        f"SELECT * FROM cases WHERE {where} ORDER BY row_number LIMIT ? OFFSET ?",
        [*params, page_size, (page - 1) * page_size],
    ).fetchall()
    return total, [dict(r) for r in rows]


def get_case(conn: sqlite3.Connection, case_id: int) -> dict:
    row = conn.execute("SELECT * FROM cases WHERE id = ?", (case_id,)).fetchone()
    if row is None:
        raise NotFound(f"case {case_id} not found")
    return dict(row)


def transition_case(conn: sqlite3.Connection, case_id: int, action: Action) -> dict:
    """Apply `action` to a case through the state machine and return the updated case.

    The UPDATE only matches if the status is still the one we validated against,
    so two concurrent requests cannot both apply a transition from the same status.
    """
    case = get_case(conn, case_id)
    current = Status(case["status"])
    new = next_status(current, action)
    with conn:
        cur = conn.execute(
            "UPDATE cases SET status = ?, updated_at = ? WHERE id = ? AND status = ?",
            (new.value, utc_now(), case_id, current.value),
        )
    if cur.rowcount != 1:
        fresh = Status(get_case(conn, case_id)["status"])
        next_status(fresh, action)  # raises with the specific reason for the new status
        raise InvalidTransition(fresh, action, "case was changed by another request; retry")
    return get_case(conn, case_id)
