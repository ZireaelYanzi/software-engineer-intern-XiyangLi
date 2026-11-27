# AI interaction record

Record interactions that influenced architecture, implementation decisions, or generated code. Include prompt excerpts, conversation links, or exported records. Routine lookups do not require entries.

Complete one entry per relevant interaction using the template below. Replace bracketed prompts and add entries as needed. If AI did not materially influence the code, state that and remove the blank entry.

## Interaction 1: Module 1 core API

| Field | Description |
|---|---|
| Tool or model | Claude Code (Claude Opus 5.5), Claude desktop app |
| Prompt or record | "tell me what do i need to do for this project, explain to me", then "Start Module 1". Claude read the exercise README and both mock contracts, then designed and generated Module 1. |
| Affected files | `q1_api/app/` (all modules), `q1_api/tests/`, `q1_api/pytest.ini`, `q1_api/README.md`, `requirements.txt`, `.gitignore`, the Database, CSV upload, and state machine rows of `REFLECTION.md` |

### Adopted output

- SQLite schema and per-request connections (`db.py`), settings from environment variables (`config.py`).
- CSV validation that rejects rows with per-field reasons and line numbers, and rejects unreadable files with `422` (`csv_import.py`).
- Single transition table and `409` reasons (`state_machine.py`), compare-and-set status updates (`repository.py`).
- Batch and review endpoints (`routers/`), response models (`schemas.py`), exception handlers (`main.py`).
- 36 pytest tests covering import validation, the lifecycle, nine invalid transitions, and a concurrent-decision race.
- `pythonpath = .` in `pytest.ini`, because the scaffold test could not import `app` when run from the repository root.
- Removal of the unused `pytest-asyncio` dependency.

### Changes and rejected output

[Record anything you change or reject after reviewing this code, and why.]

## Interaction 2: Module 2 OCR integration and export delivery

| Field | Description |
|---|---|
| Tool or model | Claude Code (Claude Opus 5.5), Claude desktop app |
| Prompt or record | "Start Module 2". Claude probed both mocks with curl, implemented the module, measured the mocks, and ran the crash-recovery and delivery experiments recorded in `REFLECTION.md`. |
| Affected files | `q1_api/app/` (`http_retry.py`, `ocr.py`, `exports.py`, `routers/exports.py`, and changes to `config.py`, `db.py`, `repository.py`, `schemas.py`, `state_machine.py`, `routers/batches.py`, `main.py`), `q1_api/tests/` (`test_ocr.py`, `test_export.py`, `test_integration.py`, `conftest.py`), `q2_integration/` (`README.md`, `measure_mocks.py`, `verify_recovery.py`), `q1_api/README.md`, sections 1 to 3 of `REFLECTION.md` |

### Adopted output

- Background OCR in a per-batch thread with a worker pool. No run state is stored; cases stay `pending` until a compare-and-set write of the final result.
- One retry helper for both services: per-attempt timeout, exponential backoff, retries on timeout, connection error, and `5xx` only.
- `ocr_retryable` to separate exhausted retries from unreadable scans, and `?retry_failed=true` to re-queue only the former.
- Export created in one `BEGIN IMMEDIATE` transaction with stored bytes, file name, and idempotency key. Delivery reuses them on every attempt and checks the receipt's `sha256`.
- Tests with a scripted `httpx.MockTransport`, plus one end-to-end test that runs the real mock servers in-process.
- Measurement and recovery scripts, and the timeout and retry defaults chosen from their output.

### Changes and rejected output

[Record anything you change or reject after reviewing this code, and why.]

## Interaction 3: Module 3 deployment and operations

| Field | Description |
|---|---|
| Tool or model | Claude Code (Claude Opus 5.5), Claude desktop app |
| Prompt or record | "Start Module 3". Claude wrote the deployment files, ran the stack in Docker Desktop, and tested nginx limits, readiness, backup retention, restore, and OCR outage recovery. |
| Affected files | `q3_deploy/` (all files), `.dockerignore`, `.gitignore`, `q1_api/app/main.py`, `db.py`, `config.py` (readiness and seeding), `q1_api/app/csv_import.py` (line number in a header error), `q1_api/tests/test_health.py`, `REFLECTION.md` sections 1, 3, and 5 |

### Adopted output

- `/api/ready` that queries the database without creating it, and optional seeding of the sample CSV into an empty database.
- API image running one uvicorn process as an unprivileged user, with an allowlist `.dockerignore`.
- Compose health checks for every service with `depends_on: condition: service_healthy`, and `NGINX_PORT` read from `.env`.
- nginx with request-time DNS, an upload limit just above the API's own, and separate read timeouts for `/api/` and `/ocr/`.
- `backup.sh` using SQLite's online backup API through `docker compose exec`, with an integrity check and retention by timestamped name.
- `smoke_test.sh` driving one batch through nginx. A runbook whose commands were all run against the stack.

### Changes and rejected output

[Record anything you change or reject after reviewing this code, and why.]

## Interaction 4: Optional task, CI workflow

| Field | Description |
|---|---|
| Tool or model | Claude Code (Claude Opus 5.5), Claude desktop app |
| Prompt or record | "CI workflow", chosen from the two optional tasks. Claude looked up the current major versions of `actions/checkout` and `actions/setup-python`, wrote the workflow, and ran its test steps locally on Python 3.12 from a clean copy. |
| Affected files | `.github/workflows/ci.yml`, `REFLECTION.md` section 5 |

### Adopted output

- A test job on Python 3.10 and 3.12, with pip caching.
- A Compose job that prepares `.env` from `.env.example`, builds, waits for every health check, runs the smoke test, prints logs on failure, and always tears the stack down.
- Read-only `contents` permission and per-job timeouts.

### Changes and rejected output

[Record anything you change or reject after reviewing this code, and why.]
