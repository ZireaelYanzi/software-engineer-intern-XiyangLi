# Implementation reflection

Complete each section before submission. Replace bracketed prompts with decisions, measurements, or evidence. Use `Not completed` or `Not measured` where applicable, and explain the gap.

## 1. Design decisions

| Decision | Rationale |
|---|---|
| Database | SQLite through the standard-library `sqlite3` module. The test suite must pass from a clean checkout with no services running, and SQLite needs no server, driver, or test double. The data is relational (batches own cases) and small (about 50 cases per batch, one API process). WAL mode lets status polling read while a writer is active. Trade-off: SQLite allows one writer at a time and suits a single API instance. Running several API instances would need MongoDB or PostgreSQL. |
| CSV upload and duplicates | Multipart upload, because staff upload from their own machines through nginx and the API cannot read a client-side path. A repeated `case_ref` keeps the first row and rejects later rows with a pointer to the first. The sample's repeats are the same applicant with a `_dup` image, so they are resubmissions. `case_ref` is unique per batch so a corrected file can be uploaded as a new batch. |
| Background OCR processing | `POST /api/batches/{id}/process` starts a thread inside the API process (`app/ocr.py`, `OcrProcessor`) and returns `202` at once. That thread sends the batch's `pending` cases to OCR through a pool of `OCR_CONCURRENCY` (default 5) worker threads. An in-memory set allows one run per batch, so a repeated call reports progress instead of starting a second run. Nothing about a run is stored: a case stays `pending` until one compare-and-set update writes its final result as `ocr_done` or `ocr_failed`. If the process dies, interrupted cases are simply still `pending`, and the next `/process` call sends them again. There is no "processing" status that could be left behind, and no lease to expire. Resending is safe because parsing has no side effects and returns the same fields for the same image. If a late result arrives for a case that already has one, the compare-and-set rejects it. I chose threads over a task queue because the README rules out a second service, and the work is I/O-bound HTTP calls, not CPU. Trade-off: with several API processes, two could process the same batch at once. The compare-and-set keeps the stored result correct, but OCR calls would be duplicated. |
| Review state machine | `q1_api/app/state_machine.py` holds one `TRANSITIONS` table that maps (current status, action) to the next status. Any pair not in the table raises `InvalidTransition` with a reason, which the API returns as HTTP `409`. OCR results and export use the same table as reviews. `repository.transition_case` writes single-case changes. Its `UPDATE ... WHERE id = ? AND status = ?` applies the change only if the status is still the one that was validated, so two concurrent decisions on one case cannot both succeed. `exports.create_export` moves a batch's approved cases to `exported` in one `BEGIN IMMEDIATE` transaction, after taking the target status from the same table. |
| Delivery idempotency key | The key is the export's file name without `.csv`, for example `EXPORT-B0001-002-20261127T090356Z`: batch id, export sequence within the batch, and creation time in UTC. `app/exports.py` creates the file name, key, file bytes, and SHA-256 once, in the same transaction that moves the cases to `exported`, and stores them on the `exports` row. Every delivery attempt, including a manual `POST /api/exports/{id}/deliver` after a crash, reads that row, so retries send the same bytes under the same key. A different export has a different sequence number and therefore a different key, even when two exports contain identical rows. A content hash could not guarantee that, because two batches built from the same CSV can produce byte-identical files. The timestamp keeps keys unique if the database is recreated and ids restart. The service deduplicates on the key alone, so the client also checks that the receipt's `sha256` matches the export and marks the delivery `failed` if it does not. |
| Startup order and readiness | `/api/health` is liveness only. `/api/ready` opens the SQLite file with `mode=rw`, which never creates an empty file, and queries the `batches` table. It returns `503` with the SQLite error when that fails. Compose health checks gate startup: the mocks' `/online`, then the API's `/api/ready`, then nginx. `depends_on: condition: service_healthy` encodes the order, and `start_interval: 1s` avoids fixed sleeps. With `chmod 000` on the database file inside the container, `/api/ready` returned `503 unable to open database file` while `/api/health` stayed `200`. |
| Backup method | `scripts/backup.sh` runs Python's `sqlite3` online backup API inside the `api` container (`docker compose exec`), runs `PRAGMA integrity_check` on the snapshot, and streams it to `q3_deploy/backups/` on the host. The backup API copies a consistent snapshot while the API keeps writing, which a file copy cannot guarantee in WAL mode. Retention sorts the timestamped names and deletes everything after the newest seven. Restoring stops `api`, deletes the old WAL and SHM files, and writes the backup over `/data/app.db` (see `q3_deploy/RUNBOOK.md`). |

## 2. Mock observations and retry configuration

| Item | Measurement or decision |
|---|---|
| Observed OCR failure rates | Method: [`q2_integration/measure_mocks.py`](q2_integration/measure_mocks.py), with both mocks started fresh with default settings (OCR seed 42, `OCR_FAIL_RATE` 0.20, `OCR_HANG_RATE` 0.10, `OCR_HANG_SECONDS` 600). It sent 1,000 parse requests for readable images, 25 at a time, with a 2 s client timeout, and cross-checked the results against `/debug/requests`. Result: 705 `ok` (70.5%), 178 HTTP `500` (17.8%), 117 `hang` (11.7%). The client's counts matched the mock's log exactly. Answered responses: p50 8.4 ms, p99 31.5 ms, max 41 ms. The 5 `badscan` images in the sample always returned `422`. In a real batch run (43 cases, 61 attempts) the mock logged 37 `ok`, 11 `error_500`, 8 `hang`, 5 `unreadable`. Account opening (seed 7, defaults): 300 first deliveries gave 192 `200` (64%), 66 `500` (22%), 42 timeouts (14%). All 42 timed-out keys had been ingested, none of the 66 `500` keys had, and retrying each timed-out key returned the original receipt with `deduplicated: true`. |
| OCR timeout | 3 s per attempt (`OCR_TIMEOUT_SECONDS`). The slowest answered response was 41 ms under 25-way concurrency, and a hang never answers within 600 s. 3 s is about 70 times the observed maximum, so a healthy response does not time out, while each hang costs 3 s instead of 10 minutes. Delivery uses the same 3 s (`ONBOARDING_TIMEOUT_SECONDS`): answered responses peaked at 62 ms, and a lost receipt is delayed 120 s. |
| Retry limit | OCR: 6 attempts in total (`OCR_MAX_ATTEMPTS`), with waits of 0.5, 1, 2, 4, and 8 s between them (`OCR_BACKOFF_SECONDS` doubled each time). Timeouts, connection errors, and `5xx` are retried. `4xx` is not, because sending the same request again returns the same answer. With the measured 29.5% transient failure rate per attempt, retries are exhausted for 0.30^6 ≈ 0.07% of cases, which is about one case in 40 batches. Five attempts would be 8% of batches and four would be 25%. Worst case per case is 6 × 3 s + 15.5 s ≈ 34 s, in the background. Delivery: 5 attempts with waits of 0.5, 1, 2, and 4 s. A lost receipt is fixed by the next attempt, so a delivery fails only if every attempt gets a `500` (0.22^5 ≈ 0.05%). Delivery runs inside the export request, so its worst case of about 22 s must stay below nginx's `proxy_read_timeout`. |
| Exhausted retries | The case becomes `ocr_failed` with `ocr_retryable: true`, `ocr_attempts: 6`, and `ocr_error` such as `retries exhausted after 6 attempts; last error: no response within 3s`. An unreadable scan becomes `ocr_failed` with `ocr_retryable: false` and the OCR service's reason. Staff find failed cases with `GET /api/batches/{id}/cases?status=ocr_failed`, and `status_counts` on the batch shows how many there are. Each failed attempt is logged as `app.http_retry ocr case_ref=… attempt=n/6 failed: …`. Next action: check `GET /online` on the OCR service, then call `POST /api/batches/{id}/process?retry_failed=true`, which re-queues only the retryable failures. An unreadable scan needs a corrected image, uploaded in a new batch. Observed once in a live run under the earlier 5-attempt, 5 s setting: `APPL-2026-0035` got `500`, `500`, `500`, `hang`, `hang` with waits of 0.5, 1, 2, and 4 s, and was stored as `retries exhausted after 5 attempts; last error: no response within 5s`. |

## 3. Verification evidence

Provide command output, excerpts, or links to artifacts for each check.

### OCR recovery

Method: `python q2_integration/verify_recovery.py ocr`, with the OCR mock running with default settings. The script processes the sample CSV once in a clean database. It then processes it in a second database, kills the API process with `SIGKILL` 1 s after `/process`, restarts the API on the same database, calls `/process` again, and compares every case's status, OCR fields, and failure reason.

```text
clean run final counts: {'ocr_done': 38, 'ocr_failed': 5}
interrupted run: API killed with SIGKILL 1s after /process; counts in the database: {'ocr_done': 20, 'ocr_failed': 3, 'pending': 20}
after restart, before processing again: {'pending': 20, 'ocr_done': 20, 'ocr_failed': 3}
after processing again: {'ocr_done': 38, 'ocr_failed': 5}

/debug/requests for the interrupted run: 57 attempts; 5 cases were sent both before the kill and after the restart:
  APPL-2026-0004: #5 hang (killed), #35 ok
  APPL-2026-0022: #21 hang (killed), #37 error_500, #53 ok
  APPL-2026-0025: #24 hang (killed), #34 error_500, #55 ok
  APPL-2026-0029: #28 error_500 (killed), #36 error_500, #54 ok
  APPL-2026-0033: #32 error_500 (killed), #33 ok

compared 43 cases (status, OCR fields, failure reason): 43 identical, 0 different []
```

Result: the kill left no case in an intermediate state, only 20 still `pending`. Processing again finished them, and the final state matched the clean run for all 43 cases. The `(killed)` entries are attempts whose responses were lost when the process died. `test_interrupted_cases_are_processed_again_with_the_same_result` in `q1_api/tests/test_ocr.py` checks the same property on every test run.

### Account-opening submission

Method: `python q2_integration/verify_recovery.py delivery --exports 15`, with both mocks running with default settings. The script approves 15 cases one at a time and exports after each approval, so each export holds one case. It then compares each export with `/debug/deliveries`.

```text
15 exports; /debug/deliveries has 15 records
  EXPORT-B0001-001-20261127T090952Z: delivered, our attempts 2, deduplicated False, ingestions 1, 0.52s
  EXPORT-B0001-002-20261127T090952Z: delivered, our attempts 1, deduplicated False, ingestions 1, 0.02s
  EXPORT-B0001-003-20261127T090952Z: delivered, our attempts 2, deduplicated False, ingestions 1, 0.52s
  EXPORT-B0001-004-20261127T090953Z: delivered, our attempts 1, deduplicated False, ingestions 1, 0.02s
  EXPORT-B0001-005-20261127T090953Z: delivered, our attempts 2, deduplicated True, ingestions 1, 3.53s
  EXPORT-B0001-006-20261127T090956Z: delivered, our attempts 1, deduplicated False, ingestions 1, 0.02s
  EXPORT-B0001-007-20261127T090956Z: delivered, our attempts 1, deduplicated False, ingestions 1, 0.01s
  EXPORT-B0001-008-20261127T090956Z: delivered, our attempts 1, deduplicated False, ingestions 1, 0.01s
  EXPORT-B0001-009-20261127T090956Z: delivered, our attempts 1, deduplicated False, ingestions 1, 0.01s
  EXPORT-B0001-010-20261127T090956Z: delivered, our attempts 1, deduplicated False, ingestions 1, 0.01s
  EXPORT-B0001-011-20261127T090957Z: delivered, our attempts 2, deduplicated False, ingestions 1, 0.52s
  EXPORT-B0001-012-20261127T090957Z: delivered, our attempts 1, deduplicated False, ingestions 1, 0.02s
  EXPORT-B0001-013-20261127T090957Z: delivered, our attempts 2, deduplicated True, ingestions 1, 3.52s
  EXPORT-B0001-014-20261127T091001Z: delivered, our attempts 3, deduplicated True, ingestions 1, 4.55s
  EXPORT-B0001-015-20261127T091005Z: delivered, our attempts 1, deduplicated False, ingestions 1, 0.02s
every export ingested exactly once: True
```

Exports 005 and 013 lost their first receipt: the attempt timed out after 3 s, and the retry under the same key returned the original receipt (`deduplicated True`). Export 014 got a `500`, then lost the receipt of its second attempt, and the third attempt returned it. Exports 001, 003, and 011 got a `500` and were ingested on the next attempt. Every export appears exactly once in `/debug/deliveries`.

Crash during delivery: `python q2_integration/verify_recovery.py delivery --crash`, with the mock started with `ONBOARDING_FAIL_RATE=0 ONBOARDING_LOST_RATE=1` so the first receipt is always lost. The API is killed while it waits for that receipt, then restarted, and the export is re-delivered.

```text
API killed during delivery; export row: id=1 key=EXPORT-B0001-001-20261127T091032Z status=pending receipt=None
/debug/deliveries after the kill: [{'delivery_id': 'DLV-0001', 'idempotency_key': 'EXPORT-B0001-001-20261127T091032Z', ..., 'attempts': 1}]
after restart, POST /api/exports/1/deliver: delivered, receipt {'delivery_id': 'DLV-0001', 'idempotency_key': 'EXPORT-B0001-001-20261127T091032Z', ..., 'attempts': 2, 'deduplicated': True}
/debug/deliveries after re-delivery: [{'delivery_id': 'DLV-0001', 'idempotency_key': 'EXPORT-B0001-001-20261127T091032Z', ..., 'attempts': 2}]
```

The export was ingested before the crash, but our database had no receipt. Re-delivery reused the stored key and recorded the original receipt. `/debug/deliveries` still holds one ingestion.

### Backup retention

Method: with the Compose stack running and an OCR run writing to the database (`POST /api/batches/1/process` started just before), `bash scripts/backup.sh` was run 7 times one second apart, then 2 more times. Sizes in bytes.

```text
== BEFORE (after 7 backups):
65536 app-20261127T093210Z.db
65536 app-20261127T093211Z.db
65536 app-20261127T093213Z.db
69632 app-20261127T093214Z.db
73728 app-20261127T093215Z.db
73728 app-20261127T093216Z.db
73728 app-20261127T093218Z.db
backup written: backups/app-20261127T093220Z.db (73728 bytes)
removed old backup: backups/app-20261127T093210Z.db
backup written: backups/app-20261127T093221Z.db (73728 bytes)
removed old backup: backups/app-20261127T093211Z.db
== AFTER (after 9 backups):
65536 app-20261127T093213Z.db
69632 app-20261127T093214Z.db
73728 app-20261127T093215Z.db
73728 app-20261127T093216Z.db
73728 app-20261127T093218Z.db
73728 app-20261127T093220Z.db
73728 app-20261127T093221Z.db
```

Result: exactly seven backups remain, and the two oldest were removed. The sizes grow as the OCR run writes, so each backup captured the live database. The newest backup passed `PRAGMA integrity_check` on the host and held 2 batches with batch 1 at 38 `ocr_done` and 5 `ocr_failed`.

Restore, following `q3_deploy/RUNBOOK.md`: batch 3 was uploaded after the newest backup was taken. Then `api` was stopped, the backup was written over the database, and `api` was started again. After the restore, `/api/ready` returned `ready`, batches 1 and 2 returned `200`, and batch 3 returned `404`.

## 4. AI-generated code requiring further review

**Compare-and-set status updates**: `transition_case` in `q1_api/app/repository.py`, and the test `test_concurrent_decision_is_applied_once` in `q1_api/tests/test_review.py`.

Behaviour in question. `transition_case` reads the case's status. It asks the state machine whether the action is allowed, then writes with `UPDATE cases SET ... WHERE id = ? AND status = ?`, using the status it read. If another request changed the status in between, the UPDATE matches 0 rows and the caller gets `409` instead of overwriting the other decision. I understand the idea, and I can trace the two-reviewer example. I am less sure the code is correct in every case, for these reasons:

- **The test does not create a real race.** It monkeypatches the first read to return a stale status, so it proves the `rowcount` check works when the read is stale. It does not run two writers at the same time. Still to do: a test with two threads, or two processes on one database file, that both decide the same case and check that only one decision is stored.
- **Status may not be enough to detect a change.** The check only notices that the status is different, not that the case was changed. If a case can leave a status and come back to it (for example `ocr_failed` → `pending` through `retry_failed`, then `pending` → `ocr_done` again), a stale writer could still match. Still to do: list every path in `TRANSITIONS` that returns to an earlier status. If such a path can race with a write, add a `version` column that every UPDATE increments and compares.
- **Column names are built with an f-string.** `SET {assignments}` uses the keyword names in `**changes`. This is safe only while every caller passes fixed names from the code. Still to do: check every call site, and consider an allowlist of column names in `transition_case`.
- **The 409 path reads the case a second time.** After a failed UPDATE, the code reads the new status and calls `next_status` again, to give a specific reason. I have not checked what happens if the case changes again between that read and the response. This seems harmless, because nothing is written, but I have not confirmed it.

## 5. Incomplete work and next steps

Unfinished requirements: none. The optional task is the CI workflow in [`.github/workflows/ci.yml`](.github/workflows/ci.yml). On every push it runs `python -m pytest q1_api/` on Python 3.10 and 3.12. A second job copies `.env.example` to `.env`, runs `docker compose build`, starts the stack with `docker compose up --wait`, and runs `scripts/smoke_test.sh` through nginx on the default port 8080.

Known limitations:

- **One API process.** OCR runs are tracked in memory, so `processing` only reflects the local process. Running several uvicorn workers or replicas could start duplicate OCR runs for one batch. Stored results would stay correct because of the compare-and-set, but OCR calls would be repeated.
- **Delivery inside the export request.** In the worst case the export request waits about 22 s. An export left `pending` by a crash is not re-sent automatically; staff call `POST /api/exports/{id}/deliver`.
- **No schema migrations.** A database created before Module 2 has to be deleted and recreated.
- **No authentication or audit trail on the staff API.** Review decisions do not record who made them.
- **Port used for local verification.** Port 8080 was taken by another program on the development machine, so local runs used `NGINX_PORT=8088`. The CI workflow runs the stack on the default 8080.

With one more day: deliver exports from a background worker that also re-sends `pending` and `failed` exports at startup; record reviewer identity and decision history; add `PRAGMA user_version` migrations.
