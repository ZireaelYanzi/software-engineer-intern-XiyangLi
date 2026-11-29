"""Q3.2: liveness, database readiness, and startup seeding."""
import dataclasses
import os

from conftest import SAMPLE_CSV
from fastapi.testclient import TestClient

from app.main import app


def test_health_and_ready(client):
    """Both endpoints answer OK when the database is present."""
    assert client.get("/api/health").json() == {"status": "ok"}
    assert client.get("/api/ready").json() == {"status": "ready"}


def test_not_ready_when_database_is_unreachable(client, tmp_path):
    """Readiness reports 503 without creating a database file, while liveness still reports OK."""
    settings = client.app.state.settings
    client.app.state.settings = dataclasses.replace(settings, database_path=str(tmp_path / "missing" / "app.db"))
    response = client.get("/api/ready")
    assert response.status_code == 503
    assert response.json()["status"] == "not ready"
    assert not os.path.exists(tmp_path / "missing" / "app.db")  # the check must not create a database
    assert client.get("/api/health").status_code == 200  # liveness is independent of the database


def test_seed_csv_is_imported_once_into_an_empty_database(db_path, monkeypatch):
    """SEED_CSV_PATH becomes batch 1 on the first startup and is not imported again on the next."""
    monkeypatch.setenv("SEED_CSV_PATH", str(SAMPLE_CSV))
    for _ in range(2):  # the second startup finds existing batches and does not import again
        with TestClient(app) as client:
            batch = client.get("/api/batches/1").json()
            assert (batch["filename"], batch["accepted_count"]) == ("account_applications.csv", 43)
            assert client.get("/api/batches/2").status_code == 404
