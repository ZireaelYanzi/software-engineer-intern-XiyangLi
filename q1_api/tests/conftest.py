"""Shared fixtures: an isolated database per test and helpers to place cases in a status."""
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import db, repository
from app.main import app
from app.state_machine import Action

SAMPLE_CSV = Path(__file__).resolve().parents[2] / "data" / "account_applications.csv"

# Actions that move a new (pending) case to each status. Module 1 has no OCR
# client yet, so tests apply OCR outcomes through the same state machine and
# repository function that the OCR worker will use.
_OCR_OK = [Action.OCR_SUCCEED]
_STAGE1_OK = _OCR_OK + [Action.STAGE1_APPROVE]
_STAGE2_OK = _STAGE1_OK + [Action.STAGE2_APPROVE]
PATH_TO = {
    "pending": [],
    "ocr_done": _OCR_OK,
    "ocr_failed": [Action.OCR_FAIL],
    "stage1_approved": _STAGE1_OK,
    "stage1_rejected": _OCR_OK + [Action.STAGE1_REJECT],
    "stage2_approved": _STAGE2_OK,
    "stage2_rejected": _STAGE1_OK + [Action.STAGE2_REJECT],
    "exported": _STAGE2_OK + [Action.EXPORT],
}


@pytest.fixture
def db_path(tmp_path, monkeypatch):
    path = tmp_path / "test.db"
    monkeypatch.setenv("DATABASE_PATH", str(path))
    return str(path)


@pytest.fixture
def client(db_path):
    with TestClient(app) as test_client:  # `with` runs the lifespan, which creates the schema
        yield test_client


@pytest.fixture
def upload(client):
    def _upload(content: bytes, filename: str = "applications.csv"):
        return client.post("/api/batches", files={"file": (filename, content, "text/csv")})

    return _upload


@pytest.fixture
def sample_batch(upload):
    response = upload(SAMPLE_CSV.read_bytes(), "account_applications.csv")
    assert response.status_code == 201, response.text
    return response.json()


@pytest.fixture
def case_in(client, sample_batch, db_path):
    """Return a function that moves the next unused sample case to `status` and returns its id."""
    listing = client.get(f"/api/batches/{sample_batch['id']}/cases", params={"page_size": 100})
    unused_ids = iter(case["id"] for case in listing.json()["items"])

    def _case_in(status: str) -> int:
        case_id = next(unused_ids)
        conn = db.connect(db_path)
        try:
            for action in PATH_TO[status]:
                repository.transition_case(conn, case_id, action)
        finally:
            conn.close()
        return case_id

    return _case_in
