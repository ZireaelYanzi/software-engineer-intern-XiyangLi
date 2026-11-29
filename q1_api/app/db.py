"""SQLite connections and schema.

SQLite is a database stored in a single file. Python's standard library
includes the `sqlite3` module, so no database server or driver is needed.

Three tables:
- batches: one row per uploaded CSV file (a "batch").
- cases:   one row per accepted applicant in a batch. The row holds the
           applicant's CSV data, the OCR result, and the review `status`,
           and is updated in place as the case moves through review.
- exports: one row per export file sent to the account-opening service.
"""
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from fastapi import Request

# `CREATE TABLE IF NOT EXISTS` makes this safe to run on every startup: it creates
# missing tables and leaves existing tables (and their data) alone.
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
    idempotency_key   TEXT    NOT NULL UNIQUE,  -- sent on every delivery attempt so the receiver ingests once
    sha256            TEXT    NOT NULL,         -- fingerprint of `content`, compared with the receipt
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
    row_number     INTEGER NOT NULL,           -- line number in the uploaded CSV
    case_ref       TEXT    NOT NULL,
    applicant_name TEXT    NOT NULL,
    id_number      TEXT    NOT NULL,
    dob            TEXT    NOT NULL,
    issue_date     TEXT    NOT NULL,
    image_ref      TEXT    NOT NULL,           -- file name of the ID scan sent to OCR
    status         TEXT    NOT NULL,           -- a state_machine.Status value
    ocr_fields     TEXT,                       -- JSON fields parsed by OCR
    ocr_error      TEXT,                       -- reason when status is ocr_failed
    ocr_retryable  INTEGER,                    -- 1 if a later OCR run could succeed
    ocr_attempts   INTEGER NOT NULL DEFAULT 0, -- attempts used by the run that stored the result
    export_id      INTEGER REFERENCES exports(id),
    created_at     TEXT    NOT NULL,
    updated_at     TEXT    NOT NULL,
    UNIQUE (batch_id, case_ref)                -- the same applicant cannot appear twice in one batch
);

-- Speeds up the most common query: "cases in batch X with status Y".
CREATE INDEX IF NOT EXISTS idx_cases_batch_status ON cases (batch_id, status);
"""


def connect(path: str) -> sqlite3.Connection:
    """Open a connection configured the way the whole application expects."""
    # timeout=5.0: if another connection holds the write lock, wait up to 5 s for it
    # instead of failing immediately with "database is locked".
    #
    # check_same_thread=False: FastAPI may open the connection in one worker thread
    # and run the endpoint in another. Each request owns its connection, so sharing
    # across threads within that request is safe.
    conn = sqlite3.connect(path, timeout=5.0, check_same_thread=False)
    # Rows can be read by column name, as in row["status"], instead of by position.
    conn.row_factory = sqlite3.Row
    # SQLite ignores REFERENCES (foreign keys) unless this is turned on for each connection.
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db(path: str) -> None:
    """Create the database folder, the file, and the tables if they do not exist yet."""
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = connect(path)
    try:
        # WAL (write-ahead logging) mode: changes are appended to a separate
        # app.db-wal file and merged into app.db later. Readers keep reading
        # app.db while a writer appends, so status polling is not blocked by the
        # OCR worker's writes. The setting is stored in the file, so it is set once here.
        conn.execute("PRAGMA journal_mode = WAL")
        conn.executescript(SCHEMA)
    finally:
        conn.close()


def readiness_error(path: str) -> str | None:
    """Return why the database is unusable, or None if it answers a query against the schema.

    Used by GET /api/ready, which Docker Compose and nginx wait on.
    """
    try:
        # mode=rw fails instead of silently creating an empty file when the volume is missing.
        # (A plain sqlite3.connect would create a new, empty database and report "ready".)
        conn = sqlite3.connect(f"{Path(path).resolve().as_uri()}?mode=rw", uri=True, timeout=2.0)
        try:
            # A real query against our schema: proves the file is a database and has our tables.
            conn.execute("SELECT 1 FROM batches LIMIT 1").fetchall()
        finally:
            conn.close()
    except sqlite3.Error as exc:
        return str(exc)
    return None


@contextmanager
def immediate_transaction(conn: sqlite3.Connection) -> Iterator[None]:
    """Take SQLite's write lock before the first read, so the reads and writes inside act as one step.

    Usage:
        with immediate_transaction(conn):
            rows = conn.execute("SELECT ...")   # nobody else can write from here...
            conn.execute("UPDATE ...")          # ...until the commit below

    A normal transaction only takes the write lock at its first write, so two
    requests could both read the same rows before either writes. BEGIN IMMEDIATE
    makes the second request wait at the BEGIN instead.
    """
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield  # the body of the `with` block runs here
    except BaseException:
        conn.rollback()  # any error undoes every change made inside the block
        raise
    conn.commit()


def get_db(request: Request) -> Iterator[sqlite3.Connection]:
    """FastAPI dependency: one connection per request.

    An endpoint declares `conn: sqlite3.Connection = Depends(get_db)`. FastAPI
    runs this function up to `yield`, passes the connection to the endpoint, and
    runs the `finally` block after the response, so the connection is always closed.
    """
    conn = connect(request.app.state.settings.database_path)
    try:
        yield conn
    finally:
        conn.close()
