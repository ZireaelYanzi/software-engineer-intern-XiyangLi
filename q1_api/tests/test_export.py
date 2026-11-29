"""Q2.3: export contents, exported-case exclusion, and exactly-once delivery."""
import csv
import hashlib
import io

import pytest
from conftest import fake_fields


@pytest.fixture
def approve(client, sample_batch, fake, run_ocr, cases_of):
    """Run OCR on the sample batch; return a function that approves cases at both stages."""
    run_ocr(sample_batch["id"])
    cases = cases_of(sample_batch["id"])

    def _approve(*case_refs, stages=(1, 2), decision="approve"):
        for ref in case_refs:
            for stage in stages:
                response = client.post(f"/api/cases/{cases[ref]['id']}/review",
                                       json={"stage": stage, "decision": decision})
                assert response.status_code == 200, response.text

    return _approve


def export(client, batch_id):
    return client.post(f"/api/batches/{batch_id}/export")


def file_rows(client, export_id):
    response = client.get(f"/api/exports/{export_id}/file")
    assert response.status_code == 200
    return response.content, list(csv.DictReader(io.StringIO(response.text)))


def test_export_contains_exactly_the_stage2_approved_cases(client, sample_batch, fake, approve, cases_of):
    """Only stage-2-approved cases are exported; the file, its hash, and the receipt agree; other cases keep their status."""
    approve("APPL-2026-0001", "APPL-2026-0003")
    approve("APPL-2026-0002", stages=(1,))  # stage 1 only
    approve("APPL-2026-0004", stages=(1,), decision="reject")
    approve("APPL-2026-0006", stages=(1,))
    approve("APPL-2026-0006", stages=(2,), decision="reject")

    response = export(client, sample_batch["id"])
    assert response.status_code == 201
    body = response.json()
    assert body["case_count"] == 2 and body["delivery_status"] == "delivered"

    content, rows = file_rows(client, body["id"])
    assert [r["case_ref"] for r in rows] == ["APPL-2026-0001", "APPL-2026-0003"]
    assert rows[0]["ocr_id_number"] == fake_fields("id_scan_0001.jpg")["id_number"]
    assert hashlib.sha256(content).hexdigest() == body["sha256"] == body["receipt"]["sha256"]

    statuses = {ref: c["status"] for ref, c in cases_of(sample_batch["id"]).items()}
    assert statuses["APPL-2026-0001"] == statuses["APPL-2026-0003"] == "exported"
    assert statuses["APPL-2026-0002"] == "stage1_approved"
    assert statuses["APPL-2026-0004"] == "stage1_rejected"
    assert statuses["APPL-2026-0006"] == "stage2_rejected"
    assert cases_of(sample_batch["id"])["APPL-2026-0001"]["export_id"] == body["id"]


def test_later_export_excludes_previously_exported_cases(client, sample_batch, fake, approve):
    """Exporting twice with nothing new gives 409; a later export has only the newly approved case and a new key."""
    approve("APPL-2026-0001")
    first = export(client, sample_batch["id"]).json()

    nothing_new = export(client, sample_batch["id"])
    assert nothing_new.status_code == 409
    assert "no new stage2_approved cases" in nothing_new.json()["detail"]

    approve("APPL-2026-0002")
    second = export(client, sample_batch["id"]).json()
    assert [r["case_ref"] for r in file_rows(client, second["id"])[1]] == ["APPL-2026-0002"]
    assert second["idempotency_key"] != first["idempotency_key"]
    assert len(fake.receipts) == 2


def test_lost_response_is_retried_with_the_same_key_and_ingested_once(client, sample_batch, fake, approve):
    """The service ingests the file but its reply is lost; the retry sends the same key and bytes and gets the original receipt."""
    fake.ingest_script = ["lost"]  # ingested, then the receipt never arrives
    approve("APPL-2026-0001")
    body = export(client, sample_batch["id"]).json()

    # Attempt 1 was ingested but timed out; attempt 2 got the stored receipt back.
    assert body["delivery_status"] == "delivered" and body["delivery_attempts"] == 2
    assert body["receipt"]["deduplicated"] is True
    assert [c["key"] for c in fake.ingest_calls] == [body["idempotency_key"]] * 2
    assert fake.ingest_calls[0]["body"] == fake.ingest_calls[1]["body"]
    assert len(fake.receipts) == 1


def test_failed_delivery_is_redelivered_later_with_the_same_key(client, sample_batch, fake, approve, cases_of):
    """Delivery that fails every attempt is marked failed; /deliver later succeeds with the same key; a delivered export is never sent again."""
    fake.ingest_script = ["500", "500", "500"]  # every allowed attempt fails
    approve("APPL-2026-0001")
    failed = export(client, sample_batch["id"]).json()

    assert failed["delivery_status"] == "failed" and failed["receipt"] is None
    assert failed["last_error"] == (
        "no receipt after 3 attempts; last error: HTTP 500: ingestion temporarily unavailable")
    assert cases_of(sample_batch["id"])["APPL-2026-0001"]["status"] == "exported"

    delivered = client.post(f"/api/exports/{failed['id']}/deliver").json()
    assert delivered["delivery_status"] == "delivered" and delivered["delivery_attempts"] == 4
    assert {c["key"] for c in fake.ingest_calls} == {failed["idempotency_key"]}

    client.post(f"/api/exports/{failed['id']}/deliver")  # already delivered: no new request
    assert len(fake.ingest_calls) == 4 and len(fake.receipts) == 1
    assert client.get(f"/api/exports/{failed['id']}").json()["delivery_status"] == "delivered"


def test_receipt_for_a_different_file_is_not_accepted(client, sample_batch, fake, approve):
    """A receipt whose sha256 is not our file's is not treated as delivered."""
    fake.ingest_script = ["mismatch"]
    approve("APPL-2026-0001")
    body = export(client, sample_batch["id"]).json()
    assert body["delivery_status"] == "failed"
    assert "sha256 does not match" in body["last_error"]


def test_export_errors(client, sample_batch):
    """Unknown batch or export ids give 404; exporting with nothing approved gives 409."""
    assert export(client, 999).status_code == 404
    assert export(client, sample_batch["id"]).status_code == 409  # nothing approved yet
    assert client.get("/api/exports/999").status_code == 404
    assert client.post("/api/exports/999/deliver").status_code == 404
