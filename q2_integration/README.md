# Module 2: OCR integration and export delivery

The OCR, export, and delivery code is in `q1_api/app/` and registered on the existing `app.main:app` application. The [Module 2 requirements](../README.md#4-module-2-ocr-integration-and-export-delivery), [OCR contract](../mock_ocr/README.md), and [account-opening contract](../mock_onboarding/README.md) define the behavior.

| Module | Responsibility |
|---|---|
| `app/http_retry.py` | POST with a per-attempt timeout and bounded exponential backoff. Retries timeouts, connection errors, and `5xx`. |
| `app/ocr.py` | OCR client and the background `OcrProcessor` that runs one thread per batch. |
| `app/exports.py` | Builds the export CSV, stores it with its idempotency key, and delivers it. |
| `app/routers/exports.py` | Export, download, and re-delivery endpoints. |

## Run without Docker

Start each service in a separate terminal from the repository root:

```bash
python3 mock_ocr/server.py
```

```bash
python3 mock_onboarding/server.py
```

```bash
cd q1_api
uvicorn app.main:app --reload
```

## Configuration

The API reads environment variables at startup. The defaults point at the mocks on `localhost`, so no configuration is needed to run without Docker. To change a value, set it in the shell that starts `uvicorn`, for example `OCR_MAX_ATTEMPTS=3 uvicorn app.main:app`.

| Variable | Default | Purpose |
|---|---|---|
| `OCR_URL` | `http://localhost:9100/ocr/parse` | OCR parse endpoint |
| `OCR_TIMEOUT_SECONDS` | `3` | Timeout for each OCR attempt |
| `OCR_MAX_ATTEMPTS` | `6` | Attempts per case, including the first |
| `OCR_BACKOFF_SECONDS` | `0.5` | Wait after the first failed attempt; doubles after each later failure |
| `OCR_CONCURRENCY` | `5` | Cases sent to OCR at the same time within a batch |
| `ONBOARDING_URL` | `http://localhost:9200/ingest` | Account-opening ingestion endpoint |
| `ONBOARDING_TIMEOUT_SECONDS` | `3` | Timeout for each delivery attempt |
| `ONBOARDING_MAX_ATTEMPTS` | `5` | Delivery attempts per export request |
| `ONBOARDING_BACKOFF_SECONDS` | `0.5` | Wait after the first failed delivery attempt; doubles after each later failure |
| `LOG_LEVEL` | `INFO` | Application log level |

[REFLECTION.md](../REFLECTION.md#2-mock-observations-and-retry-configuration) explains the measurements behind the default timeouts and retry limits.

## Endpoints

| Endpoint | Behavior |
|---|---|
| `POST /api/batches/{id}/process` | Starts OCR for every `pending` case in the background and returns `202` with the batch and `processing: true`. While a run is active, a repeated call returns progress without starting another. `?retry_failed=true` first re-queues `ocr_failed` cases whose failure was transient (`ocr_retryable: true`). Unreadable scans stay failed. |
| `GET /api/batches/{id}` | Progress: `status_counts` and `processing`. |
| `POST /api/batches/{id}/export` | Writes a CSV of the batch's `stage2_approved` cases, moves them to `exported`, delivers the file, and returns `201` with the export and its receipt. Returns `409` when there are no new approved cases. If delivery fails, the export is kept with `delivery_status: failed` and `last_error`. |
| `GET /api/exports/{id}` | Export metadata, delivery status, attempts, and the stored receipt. |
| `GET /api/exports/{id}/file` | The exact CSV bytes that were delivered. |
| `POST /api/exports/{id}/deliver` | Re-delivers a `failed` or interrupted (`pending`) export with its original idempotency key. A delivered export is returned unchanged. |

One batch from import to delivery, with the mocks and API running:

```bash
curl -X POST localhost:8000/api/batches -F file=@data/account_applications.csv
curl -X POST localhost:8000/api/batches/1/process
curl localhost:8000/api/batches/1
curl "localhost:8000/api/batches/1/cases?status=ocr_done&page_size=1"
curl -X POST localhost:8000/api/cases/1/review -H 'Content-Type: application/json' -d '{"stage": 1, "decision": "approve"}'
curl -X POST localhost:8000/api/cases/1/review -H 'Content-Type: application/json' -d '{"stage": 2, "decision": "approve"}'
curl -X POST localhost:8000/api/batches/1/export
curl localhost:9200/debug/deliveries
```

Use the `id` of an `ocr_done` case from the fourth command in the review commands.

## Evidence scripts

Run these from the repository root with the mocks running. They start and kill their own API process on port 8765 with temporary databases. [REFLECTION.md](../REFLECTION.md#3-verification-evidence) records their output.

| Command | What it shows |
|---|---|
| `python q2_integration/measure_mocks.py` | Observed outcome rates and response times of both mocks |
| `python q2_integration/verify_recovery.py ocr` | A clean run versus a run killed with `SIGKILL` and processed again |
| `python q2_integration/verify_recovery.py delivery` | One ingestion per export in `/debug/deliveries`, including lost receipts |
| `python q2_integration/verify_recovery.py delivery --crash` | Re-delivery after the API dies while waiting for a lost receipt. Start the account-opening mock with `ONBOARDING_FAIL_RATE=0 ONBOARDING_LOST_RATE=1`. |
