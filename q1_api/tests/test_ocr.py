"""Q2.1 and Q2.2: background OCR, retries, failure reasons, and processing again after interruption."""
from conftest import SAMPLE_CSV, fake_fields


def counts(batch: dict) -> dict:
    return {status: n for status, n in batch["status_counts"].items() if n}


def test_process_returns_before_ocr_finishes(client, sample_batch, fake, run_ocr):
    """/process answers 202 while every OCR call is still held, so the request does not wait for OCR."""
    batch_id = sample_batch["id"]
    fake.ocr_released.clear()  # every OCR call now waits

    response = client.post(f"/api/batches/{batch_id}/process")
    assert response.status_code == 202
    assert response.json()["processing"] is True
    assert counts(client.get(f"/api/batches/{batch_id}").json()) == {"pending": 43}

    fake.ocr_released.set()
    assert counts(run_ocr(batch_id)) == {"ocr_done": 38, "ocr_failed": 5}


def test_results_are_stored_and_unreadable_scans_fail_with_the_service_reason(
    sample_batch, fake, run_ocr, cases_of
):
    """Parsed fields are stored; an unreadable scan fails once with the service's own reason and is not retried."""
    run_ocr(sample_batch["id"])
    cases = cases_of(sample_batch["id"])

    done = cases["APPL-2026-0001"]
    assert done["status"] == "ocr_done"
    assert done["ocr_fields"] == fake_fields("id_scan_0001.jpg")
    assert done["ocr_attempts"] == 1

    unreadable = cases["APPL-2026-0009"]
    assert unreadable["status"] == "ocr_failed"
    assert unreadable["ocr_error"] == (
        "OCR rejected the scan (HTTP 422): cannot read 'id_badscan_0009.jpg' (scan quality)")
    assert unreadable["ocr_retryable"] is False
    assert fake.ocr_calls.count("id_badscan_0009.jpg") == 1  # a bad scan is not retried


def test_transient_failures_are_retried(sample_batch, fake, run_ocr, cases_of):
    """A 500 then a timeout are retried, and the third attempt succeeds."""
    fake.ocr_script["id_scan_0001.jpg"] = ["500", "timeout"]
    run_ocr(sample_batch["id"])

    case = cases_of(sample_batch["id"])["APPL-2026-0001"]
    assert case["status"] == "ocr_done" and case["ocr_attempts"] == 3
    assert case["ocr_fields"] == fake_fields("id_scan_0001.jpg")


def test_exhausted_retries_fail_with_reason_and_can_be_requeued(sample_batch, fake, run_ocr, cases_of):
    """After all attempts fail the case is a retryable failure; retry_failed=true re-queues it but not unreadable scans."""
    batch_id = sample_batch["id"]
    fake.ocr_script["id_scan_0001.jpg"] = ["500", "timeout", "500"]  # all three allowed attempts fail
    run_ocr(batch_id)

    failed = cases_of(batch_id)["APPL-2026-0001"]
    assert failed["status"] == "ocr_failed" and failed["ocr_retryable"] is True
    assert failed["ocr_error"] == (
        "retries exhausted after 3 attempts; last error: HTTP 500: internal OCR engine error (transient)")

    assert counts(run_ocr(batch_id, retry_failed="true")) == {"ocr_done": 38, "ocr_failed": 5}
    cases = cases_of(batch_id)
    assert cases["APPL-2026-0001"]["status"] == "ocr_done"
    assert cases["APPL-2026-0001"]["ocr_error"] is None
    assert cases["APPL-2026-0009"]["status"] == "ocr_failed"  # unreadable scans are not re-queued
    assert fake.ocr_calls.count("id_badscan_0009.jpg") == 1


def test_processing_again_sends_only_pending_cases(sample_batch, fake, run_ocr, cases_of):
    """A second /process sends no requests when nothing is pending, and changes no case."""
    batch_id = sample_batch["id"]
    run_ocr(batch_id)
    before, calls = cases_of(batch_id), len(fake.ocr_calls)

    run_ocr(batch_id)
    assert len(fake.ocr_calls) == calls
    assert cases_of(batch_id) == before


def test_interrupted_cases_are_processed_again_with_the_same_result(
    client, upload, sample_batch, fake, run_ocr, cases_of
):
    """A worker dying mid-case leaves the case pending; processing again matches a clean run."""
    interrupted = upload(SAMPLE_CSV.read_bytes()).json()["id"]
    crashed = [f"id_scan_{n:04d}.jpg" for n in (1, 2, 3, 10, 20, 30)]
    for image_ref in crashed:
        fake.ocr_script[image_ref] = ["crash"]

    # First run: the 6 "crashed" cases are left pending. Second run: only those 6 are sent again.
    assert counts(run_ocr(interrupted)) == {"pending": 6, "ocr_done": 32, "ocr_failed": 5}
    assert counts(run_ocr(interrupted)) == {"ocr_done": 38, "ocr_failed": 5}

    run_ocr(sample_batch["id"])  # clean run of the same file, after the crash script is used up

    def final_state(batch_id):
        return {ref: (c["status"], c["ocr_fields"], c["ocr_error"]) for ref, c in cases_of(batch_id).items()}

    assert final_state(interrupted) == final_state(sample_batch["id"])
    for image_ref in crashed:
        assert fake.ocr_calls.count(image_ref) == 3  # crashed attempt, retry run, clean batch


def test_process_unknown_batch_returns_404(client):
    """Processing a batch id that does not exist gives 404."""
    assert client.post("/api/batches/999/process").status_code == 404
