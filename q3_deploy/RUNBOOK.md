# Operations runbook

Run commands from `q3_deploy/`. Examples use port `8080`; use the `NGINX_PORT` value from `.env` if it differs. The database is SQLite at `/data/app.db` on the `api_data` volume, and the `api` service is its only writer.

## Start the system

1. `cp .env.example .env`. The example values work as they are. No secrets are needed. Change `NGINX_PORT` only if port 8080 is taken.
2. `docker compose up --build` (add `-d` to run in the background). Compose starts the mocks first, then `api` once both mocks are healthy, then `nginx` once `api` is ready. `docker compose ps` then shows all four services as `(healthy)`.
3. `curl localhost:8080/api/ready`. Expected: `{"status":"ready"}`. A `503` with `"database: …"` means the database file is unreachable. `/api/health` reports liveness only.
4. In another terminal, `bash scripts/smoke_test.sh`. Expected: every step is printed, followed by `delivery delivered`, a receipt `DLV-…` with the export's idempotency key, and `SMOKE TEST PASSED`.

## Read logs

`docker compose logs --tail=100 api mock_ocr mock_onboarding nginx`. Add `-f` to follow new output.

There is no separate database service, so database errors appear in the `api` log. To trace work, filter the `api` log, for example `docker compose logs api | grep 'case_ref=APPL-2026-0009'`:

- `ocr batch=<id>` marks the start and end of an OCR run.
- `ocr case_ref=<ref>` gives each failed attempt (`attempt=n/6 failed: <reason>`) and the final result (`status=… attempts=…`).
- `delivery export=<file name>` gives failed delivery attempts. `curl localhost:8080/api/exports/<id>` shows the delivery status and stored receipt.

## Diagnose OCR failures

1. Check that the API can reach OCR:
   `docker compose exec api python -c "import urllib.request; print(urllib.request.urlopen('http://mock_ocr:9100/online', timeout=3).read().decode())"`.
   Expected: `{"online": true}`. A `URLError` means OCR is down or unreachable; check `docker compose ps mock_ocr`.
2. Inspect `docker compose logs --tail=100 mock_ocr api`, then list failed cases with `ocr_error` and `ocr_retryable`:
   `curl -s "localhost:8080/api/batches/<id>/cases?status=ocr_failed" | python3 -m json.tool`.
   The OCR service's own attempt log is at `docker compose exec mock_ocr python -c "import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:9100/debug/requests').read().decode())"`.
3. When OCR is unavailable, run `docker compose restart mock_ocr` (or wait for the vendor) and repeat step 1. For timeouts or exhausted retries (`ocr_retryable: true`), run `curl -X POST "localhost:8080/api/batches/<id>/process?retry_failed=true"`, which re-queues them and processes them with any cases still `pending`. Cases left `pending` by an API crash or restart need only `curl -X POST localhost:8080/api/batches/<id>/process`. An unreadable scan (`ocr_retryable: false`, with HTTP 422 in the reason) requires a corrected image before processing again. Upload the corrected row in a new batch.

An export with `delivery_status` `failed`, or left `pending` by a crash, is re-sent with `curl -X POST localhost:8080/api/exports/<id>/deliver`. The re-send reuses the export's idempotency key, so the account-opening service cannot ingest it twice.

## Restore a backup

`bash scripts/backup.sh` backs up the running system to `backups/app-<UTC timestamp>.db` and keeps the 7 newest files.

1. Select a backup with `ls backups/`, then stop database writes with `docker compose stop api`. nginx returns `502` for `/api/` until step 3.
2. Replace the database and remove the old database's WAL files:
   `docker compose run --rm --no-deps -T api sh -c 'rm -f "$DATABASE_PATH-wal" "$DATABASE_PATH-shm" && cat > "$DATABASE_PATH"' < backups/app-<timestamp>.db`
3. `docker compose up -d --wait api`, then `curl localhost:8080/api/ready` and `curl localhost:8080/api/batches/<id>`. Expected: `{"status":"ready"}`, and batches and case statuses as they were when the backup was taken. Changes made after the backup are gone.
