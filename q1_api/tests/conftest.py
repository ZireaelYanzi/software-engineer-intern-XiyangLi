"""Shared fixtures: an isolated database per test, fake external services, and helpers."""
import hashlib
import json
import threading
import time
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from app import db, repository
from app.main import app
from app.state_machine import Action

SAMPLE_CSV = Path(__file__).resolve().parents[2] / "data" / "account_applications.csv"


@pytest.fixture(autouse=True)
def fast_settings(monkeypatch):
    """Small retry limits, no backoff, and unroutable hosts so no test reaches a real service by accident."""
    for name, value in {
        "OCR_URL": "http://ocr.invalid/ocr/parse",
        "OCR_MAX_ATTEMPTS": "3",
        "OCR_TIMEOUT_SECONDS": "1",
        "OCR_BACKOFF_SECONDS": "0",
        "ONBOARDING_URL": "http://onboarding.invalid/ingest",
        "ONBOARDING_MAX_ATTEMPTS": "3",
        "ONBOARDING_TIMEOUT_SECONDS": "1",
        "ONBOARDING_BACKOFF_SECONDS": "0",
    }.items():
        monkeypatch.setenv(name, value)


def fake_fields(image_ref: str) -> dict:
    h = int(hashlib.sha256(image_ref.encode()).hexdigest(), 16)
    return {"id_number": f"TEST-ID-{h % 900000 + 100000}", "full_name": f"Test Applicant {h % 10000:04d}",
            "dob": "1980-01-01", "issue_date": "2020-01-01", "confidence": 0.9}


class FakeServices:
    """Both external services behind one httpx.MockTransport, scripted per test.

    OCR: each call for an image takes the next outcome from `ocr_script[image_ref]`
    ("500", "timeout", or "crash"), then succeeds. Images containing "badscan"
    always return 422, like the real mock.

    Account opening: each new key takes the next outcome from `ingest_script`
    ("500", "lost", or "mismatch"), then succeeds. A known key returns its original
    receipt with `deduplicated: true`, like the real mock. "lost" stores the
    receipt and then times out, like a response lost after ingestion.
    """

    def __init__(self):
        self.ocr_script: dict[str, list[str]] = {}
        self.ocr_calls: list[str] = []
        self.ocr_released = threading.Event()
        self.ocr_released.set()  # clear() to hold every OCR response until set() again
        self.ingest_script: list[str] = []
        self.ingest_calls: list[dict] = []
        self.receipts: dict[str, dict] = {}

    def handle(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/ocr/parse":
            return self._ocr(request)
        if request.url.path == "/ingest":
            return self._ingest(request)
        return httpx.Response(404)

    def _ocr(self, request: httpx.Request) -> httpx.Response:
        image_ref = json.loads(request.content)["image_ref"]
        self.ocr_calls.append(image_ref)
        self.ocr_released.wait(timeout=10)
        if "badscan" in image_ref:
            return httpx.Response(422, json={"error": f"cannot read '{image_ref}' (scan quality)"})
        script = self.ocr_script.get(image_ref)
        outcome = script.pop(0) if script else "ok"
        if outcome == "500":
            return httpx.Response(500, json={"error": "internal OCR engine error (transient)"})
        if outcome == "timeout":
            raise httpx.ReadTimeout("simulated hang", request=request)
        if outcome == "crash":
            raise RuntimeError("simulated worker crash")
        return httpx.Response(200, json=fake_fields(image_ref))

    def _ingest(self, request: httpx.Request) -> httpx.Response:
        key = request.headers["Idempotency-Key"]
        self.ingest_calls.append({"key": key, "file_name": request.headers["X-File-Name"], "body": request.content})
        if key in self.receipts:
            self.receipts[key]["attempts"] += 1
            return httpx.Response(200, json={**self.receipts[key], "deduplicated": True})
        outcome = self.ingest_script.pop(0) if self.ingest_script else "ok"
        if outcome == "500":
            return httpx.Response(500, json={"error": "ingestion temporarily unavailable"})
        sha256 = "0" * 64 if outcome == "mismatch" else hashlib.sha256(request.content).hexdigest()
        receipt = {"delivery_id": f"DLV-{len(self.receipts) + 1:04d}", "idempotency_key": key,
                   "file_name": request.headers["X-File-Name"], "sha256": sha256, "ingested_at": 0, "attempts": 1}
        self.receipts[key] = receipt
        if outcome == "lost":
            raise httpx.ReadTimeout("simulated lost response", request=request)
        return httpx.Response(200, json=receipt)


@pytest.fixture
def fake(client):
    services = FakeServices()
    client.app.state.http_transport = httpx.MockTransport(services.handle)
    return services


@pytest.fixture
def run_ocr(client):
    """Start processing and wait until the batch's OCR run has finished."""

    def _run(batch_id: int, **params) -> dict:
        response = client.post(f"/api/batches/{batch_id}/process", params=params)
        assert response.status_code == 202, response.text
        deadline = time.monotonic() + 15
        while (batch := client.get(f"/api/batches/{batch_id}").json())["processing"]:
            assert time.monotonic() < deadline, "OCR run did not finish"
            time.sleep(0.01)
        return batch

    return _run


@pytest.fixture
def cases_of(client):
    """Return a function that maps case_ref -> case for every case in a batch."""

    def _cases(batch_id: int) -> dict[str, dict]:
        items = client.get(f"/api/batches/{batch_id}/cases", params={"page_size": 100}).json()["items"]
        return {case["case_ref"]: case for case in items}

    return _cases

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
