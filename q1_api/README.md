# Module 1: Core API

FastAPI service that imports account-application batches and records two-stage review decisions. The entry point is `app.main:app`. The [Module 1 requirements](../README.md#3-module-1-core-api) define the scope.

## Start the API

From the repository root:

```bash
python -m pip install -r requirements.txt
cd q1_api
uvicorn app.main:app --reload
```

Interactive API docs are served at `http://localhost:8000/docs`.

| Variable | Default | Purpose |
|---|---|---|
| `DATABASE_PATH` | `q1_api/app.db` | SQLite database file. Created with its schema at startup. |
| `MAX_UPLOAD_BYTES` | `5242880` (5 MB) | Largest accepted CSV upload. Larger files return `413`. |

The OCR and account-opening settings, and the processing and export endpoints, are documented in [q2_integration/README.md](../q2_integration/README.md). A database created before Module 2 lacks the OCR and export columns, so delete `q1_api/app.db` once after upgrading.

## Endpoints

| Endpoint | Behavior |
|---|---|
| `POST /api/batches` | Multipart upload with the CSV in field `file`. Returns `201` with the batch, accepted and rejected counts, and a reason for each rejected row. |
| `GET /api/batches/{id}` | Batch details, `status_counts` for every status, and rejected rows. |
| `GET /api/batches/{id}/cases?status=&page=1&page_size=20` | Cases in file order. `page_size` is 1 to 100. An unknown `status` returns `422`. |
| `POST /api/cases/{id}/review` | Body `{"stage": 1, "decision": "approve"}`. `stage` is `1` or `2`; `decision` is `approve` or `reject`. An invalid transition returns `409` with a reason. |
| `GET /api/health` | Liveness. |

```bash
curl -X POST localhost:8000/api/batches -F file=@../data/account_applications.csv
curl "localhost:8000/api/batches/1/cases?status=pending&page=1&page_size=10"
curl -X POST localhost:8000/api/cases/1/review \
  -H 'Content-Type: application/json' -d '{"stage": 1, "decision": "approve"}'
```

**Upload method.** The batch endpoint takes a multipart upload rather than a file path. Staff upload from their own machines through nginx, so the API cannot read their files, and a path would only work for files already on the server.

## Import validation

A problem with the whole file returns `422` and creates no batch: the file is not UTF-8, is empty, lacks a required column, or has a header but no data rows.

A problem with a row rejects only that row. Each rejected row reports `row` (the line number in the file, where the header is line 1), `case_ref`, and `errors` as a list of `{field, message}`. A row is rejected when:

- `case_ref`, `applicant_name`, `id_number`, or `image_ref` is empty.
- `id_number` does not start with `TEST-ID-`.
- `dob` or `issue_date` is not a real `YYYY-MM-DD` date, is in the future, or `issue_date` is before `dob`.
- `case_ref` repeats an earlier row in the same file. The first row is kept. In the sample, the repeats are the same applicant resubmitted with a `_dup` image.
- The row has more values than the header.

`case_ref` is unique within a batch, so staff correct rejected rows and upload them as a new batch. The sample CSV imports with 43 accepted and 7 rejected rows.

## Review state machine

```text
pending -> ocr_done -> stage1_approved -> stage2_approved -> exported
  ^  |        |               |
  |  v        v               v
ocr_failed  stage1_rejected  stage2_rejected
```

[`app/state_machine.py`](app/state_machine.py) holds the only transition table. [`repository.transition_case`](app/repository.py) changes one case's status, and [`exports.create_export`](app/exports.py) moves a batch's approved cases to `exported` after checking the same table. Rejected and exported cases have no further transitions. `ocr_failed -> pending` is the staff re-queue after a transient OCR failure (`/process?retry_failed=true`).

Review tests that need an OCR result move cases to `ocr_done` or `ocr_failed` through `transition_case`, the same function the OCR worker uses.

## Run tests

From the repository root:

```bash
python -m pytest q1_api/
```
