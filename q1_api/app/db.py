"""SQLite connections and schema."""
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from fastapi import Request

SCHEMA = """
CREATE TABLE IF NOT EXISTS batches (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    filename       TEXT    NOT NULL,
    created_at     TEXT    NOT NULL,
    accepted_count INTEGER NOT NULL,
    rejected_count INTEGER NOT NULL,
    rejected_rows  TEXT    NOT NULL  -- JSON list of {row, case_ref, errors}
);

CREATE TABLE IF NOT EXISTS exports (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    batch_id          INTEGER NOT NULL REFERENCES batches(id),
    file_name         TEXT    NOT NULL UNIQUE,
    idempotency_key   TEXT    NOT NULL UNIQUE,
    sha256            TEXT    NOT NULL,
    case_count        INTEGER NOT NULL,
    content           BLOB    NOT NULL,  -- exact bytes sent on every delivery attempt
    created_at        TEXT    NOT NULL,
    delivery_status   TEXT    NOT NULL,  -- pending | delivered | failed
    delivery_attempts INTEGER NOT NULL DEFAULT 0,
    last_error        TEXT,
    receipt           TEXT,              -- JSON receipt from the account-opening service
    delivered_at      TEXT
);

CREATE TABLE IF NOT EXISTS cases (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    batch_id       INTEGER NOT NULL REFERENCES batches(id),
    row_number     INTEGER NOT NULL,
    case_ref       TEXT    NOT NULL,
    applicant_name TEXT    NOT NULL,
    id_number      TEXT    NOT NULL,
    dob            TEXT    NOT NULL,
    issue_date     TEXT    NOT NULL,
    image_ref      TEXT    NOT NULL,
    status         TEXT    NOT NULL,
    ocr_fields     TEXT,                       -- JSON fields parsed by OCR
    ocr_error      TEXT,                       -- reason when status is ocr_failed
    ocr_retryable  INTEGER,                    -- 1 if a later OCR run could succeed
    ocr_attempts   INTEGER NOT NULL DEFAULT 0, -- attempts used by the run that stored the result
    export_id      INTEGER REFERENCES exports(id),
    created_at     TEXT    NOT NULL,
    updated_at     TEXT    NOT NULL,
    UNIQUE (batch_id, case_ref)
);

CREATE INDEX IF NOT EXISTS idx_cases_batch_status ON cases (batch_id, status);
"""


def connect(path: str) -> sqlite3.Connection:
    # FastAPI may open the connection in one worker thread and run the endpoint
    # in another. Each request owns its connection, so sharing across threads
    # within that request is safe.
    conn = sqlite3.connect(path, timeout=5.0, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db(path: str) -> None:
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = connect(path)
    try:
        # WAL lets readers (status polling) run while a writer holds the lock.
        conn.execute("PRAGMA journal_mode = WAL")
        conn.executescript(SCHEMA)
    finally:
        conn.close()


def readiness_error(path: str) -> str | None:
    """Return why the database is unusable, or None if it answers a query against the schema."""
    try:
        # mode=rw fails instead of silently creating an empty file when the volume is missing.
        conn = sqlite3.connect(f"{Path(path).resolve().as_uri()}?mode=rw", uri=True, timeout=2.0)
        try:
            conn.execute("SELECT 1 FROM batches LIMIT 1").fetchall()
        finally:
            conn.close()
    except sqlite3.Error as exc:
        return str(exc)
    return None


@contextmanager
def immediate_transaction(conn: sqlite3.Connection) -> Iterator[None]:
    """Take SQLite's write lock before the first read, so the reads and writes inside act as one step."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield
    except BaseException:
        conn.rollback()
        raise
    conn.commit()


def get_db(request: Request) -> Iterator[sqlite3.Connection]:
    """FastAPI dependency: one connection per request."""
    conn = connect(request.app.state.settings.database_path)
    try:
        yield conn
    finally:
        conn.close()
