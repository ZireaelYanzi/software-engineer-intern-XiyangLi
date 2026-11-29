"""One batch end to end against the real mock services, run in-process on free ports.

The other tests use FakeServices. This one loads the exercise's own
mock_ocr/server.py and mock_onboarding/server.py, so it checks that our client
matches the real contracts. Random failures use fixed seeds, so the run is the
same every time.
"""
import collections
import importlib.util
import random
import threading
import time
from http.server import ThreadingHTTPServer
from pathlib import Path

import httpx
import pytest
from conftest import SAMPLE_CSV
from fastapi.testclient import TestClient

from app.main import app

REPO = Path(__file__).resolve().parents[2]


def start_mock(relative_path: str, seed: int, **overrides):
    """Load a mock's server.py, override its module settings, and serve it on a free port."""
    spec = importlib.util.spec_from_file_location(f"mock_{Path(relative_path).parent.name}", REPO / relative_path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module._rng = random.Random(seed)  # fixed seed: the same "random" failures on every run
    for name, value in overrides.items():  # e.g. shorten the mock's 600 s hang to 1 s
        setattr(module, name, value)
    server = ThreadingHTTPServer(("127.0.0.1", 0), module.Handler)  # port 0: the OS picks a free port
    server.handle_error = lambda request, address: None  # a delayed reply to a client that gave up is expected
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_address[1]}"


@pytest.fixture
def mocks(monkeypatch):
    # OCR keeps its default 20% HTTP 500 and 10% hang rates; hangs are shortened to 1 s.
    ocr, ocr_url = start_mock("mock_ocr/server.py", seed=42, HANG_SECONDS=1.0)
    # Every first delivery is ingested and then delayed, so the receipt is always "lost".
    onboarding, onboarding_url = start_mock(
        "mock_onboarding/server.py", seed=7, FAIL_RATE=0.0, LOST_RATE=1.0, LOST_SECONDS=1.0)
    for name, value in {
        "OCR_URL": f"{ocr_url}/ocr/parse",
        "OCR_TIMEOUT_SECONDS": "0.3",
        "OCR_MAX_ATTEMPTS": "10",  # makes exhausting retries vanishingly unlikely (0.3 ** 10 per case)
        "ONBOARDING_URL": f"{onboarding_url}/ingest",
        "ONBOARDING_TIMEOUT_SECONDS": "0.3",
    }.items():
        monkeypatch.setenv(name, value)
    yield ocr_url, onboarding_url
    for server in (ocr, onboarding):
        server.shutdown()
        server.server_close()


def test_one_batch_from_upload_to_delivery(db_path, mocks):
    """Upload, OCR with real random failures, two approvals, and an export whose first receipt is always lost."""
    ocr_url, onboarding_url = mocks
    with TestClient(app) as client:
        batch_id = client.post("/api/batches", files={"file": ("a.csv", SAMPLE_CSV.read_bytes())}).json()["id"]
        assert client.post(f"/api/batches/{batch_id}/process").status_code == 202

        deadline = time.monotonic() + 30
        while (batch := client.get(f"/api/batches/{batch_id}").json())["processing"]:
            assert time.monotonic() < deadline
            time.sleep(0.05)
        assert batch["status_counts"]["ocr_done"] == 38
        assert batch["status_counts"]["ocr_failed"] == 5

        failed = client.get(f"/api/batches/{batch_id}/cases", params={"status": "ocr_failed"}).json()["items"]
        assert all("badscan" in c["image_ref"] and "(scan quality)" in c["ocr_error"] for c in failed)

        done = client.get(f"/api/batches/{batch_id}/cases", params={"status": "ocr_done"}).json()["items"]
        for case in done[:2]:
            for stage in (1, 2):
                client.post(f"/api/cases/{case['id']}/review", json={"stage": stage, "decision": "approve"})
        export = client.post(f"/api/batches/{batch_id}/export").json()

    assert export["delivery_status"] == "delivered" and export["receipt"]["deduplicated"] is True
    deliveries = httpx.get(f"{onboarding_url}/debug/deliveries").json()
    assert [(d["idempotency_key"], d["attempts"]) for d in deliveries] == [(export["idempotency_key"], 2)]

    outcomes = collections.Counter(r["outcome"] for r in httpx.get(f"{ocr_url}/debug/requests").json())
    assert outcomes["ok"] == 38 and outcomes["unreadable"] == 5
