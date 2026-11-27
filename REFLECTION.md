# Implementation reflection

Complete each section before submission. Replace bracketed prompts with decisions, measurements, or evidence. Use `Not completed` or `Not measured` where applicable, and explain the gap.

## 1. Design decisions

| Decision | Rationale |
|---|---|
| Database | SQLite through the standard-library `sqlite3` module. The test suite must pass from a clean checkout with no services running, and SQLite needs no server, driver, or test double. The data is relational (batches own cases) and small (about 50 cases per batch, one API process). WAL mode lets status polling read while a writer is active. Trade-off: SQLite allows one writer at a time and suits a single API instance. Running several API instances would need MongoDB or PostgreSQL. |
| CSV upload and duplicates | Multipart upload, because staff upload from their own machines through nginx and the API cannot read a client-side path. A repeated `case_ref` keeps the first row and rejects later rows with a pointer to the first. The sample's repeats are the same applicant with a `_dup` image, so they are resubmissions. `case_ref` is unique per batch so a corrected file can be uploaded as a new batch. |
| Background OCR processing | [Describe how work is scheduled and how interrupted cases are processed again. Explain the approach.] |
| Review state machine | `q1_api/app/state_machine.py` holds one `TRANSITIONS` table that maps (current status, action) to the next status. Any pair not in the table raises `InvalidTransition` with a reason, which the API returns as HTTP `409`. OCR results and export use the same table as reviews. `repository.transition_case` is the only code that writes `cases.status`. Its `UPDATE ... WHERE id = ? AND status = ?` applies the change only if the status is still the one that was validated, so two concurrent decisions on one case cannot both succeed. |
| Delivery idempotency key | [Identify the source of the key. Explain why retries reuse it and different exports receive different keys.] |

## 2. Mock observations and retry configuration

| Item | Measurement or decision |
|---|---|
| Observed OCR failure rates | [Record attempt counts and outcome rates. Describe the measurement method and test configuration.] |
| OCR timeout | [Record the timeout in seconds and explain the value using observations.] |
| Retry limit | [Record the attempt limit and backoff behavior.] |
| Exhausted retries | [Describe the stored status and reason, how staff find failed cases, and the next operational action.] |

## 3. Verification evidence

Provide command output, excerpts, or links to artifacts for each check.

### OCR recovery

[Include `/debug/requests` records and a final-state comparison between a clean run and a run interrupted by a worker termination, then processed again. State the result.]

### Account-opening submission

[Include `/debug/deliveries` records showing exactly one ingestion per export, including delivery retries after a lost response.]

### Backup retention

[Include before-and-after file listings showing that only the seven most recent backups remain.]

## 4. AI-generated code requiring further review

[Identify AI-generated code you do not fully understand. Include file paths, the behavior in question, and the review still needed. Enter `None` if applicable.]

## 5. Incomplete work and next steps

[List unfinished requirements, known failures, and their effect on the workflow. Describe what you would address with one additional day.]
