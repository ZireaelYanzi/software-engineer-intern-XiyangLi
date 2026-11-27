# Module 3: Deployment and operations

Complete the supplied deployment stubs to meet the [Module 3 requirements](../README.md#5-module-3-deployment-and-operations).

| File | Required content |
|---|---|
| `Dockerfile` | API image, dependencies, application files, and startup command |
| `docker-compose.yml` | Services, persistent storage, health checks, and startup dependencies |
| `nginx.conf` | API and OCR routing, request-body limit, and proxy timeouts |
| `.env.example` | Environment variable names and non-secret example values |
| `scripts/backup.sh` | Database backup and retention of the seven most recent files |
| `scripts/smoke_test.sh` | One batch through import, OCR, both reviews, export, and delivery |
| `RUNBOOK.md` | Tested startup, log access, OCR diagnosis, and restore instructions |

The Compose build context for the API is the repository root. Dockerfile `COPY` paths must use that context. Keep filenames and service names as specified in the [repository layout](../README.md#2-fixed-structure-and-naming).

## Configure and start

Run these commands from `q3_deploy/` after completing the deployment files:

```bash
cp .env.example .env
docker compose up --build
```

Set the database and service addresses in `.env` for the implemented configuration. Keep `.env` out of Git. Record the configuration steps and startup checks in [RUNBOOK.md](RUNBOOK.md).

After startup, run the smoke test in another terminal from `q3_deploy/`:

```bash
bash scripts/smoke_test.sh
```

## Configure nginx

Preserve `/ocr/parse` when forwarding OCR requests. A `proxy_pass` URI can change the forwarded path. Verify the received path against the [OCR endpoint](../mock_ocr/README.md#request-contract).

Set `client_max_body_size` for the expected upload sizes and test the limit. Set `proxy_read_timeout` to match the intended client-visible behavior during an upstream delay. Document the rationale for the chosen values.

Verify that `/api/*` reaches the API and `/ocr/*` reaches the mock OCR service through nginx.

## Implementation notes

The database is SQLite on the named volume `api_data`, mounted at `/data`. The API image runs one uvicorn process as an unprivileged user. The repository-root `.dockerignore` limits the build context to the files the image copies. With `SEED_CSV_PATH` set, as in `.env.example`, an empty database is seeded with the sample CSV as batch 1.

| Setting | Value | Reason | Tested result |
|---|---|---|---|
| `proxy_pass` | `$api_upstream`, `$ocr_upstream` (no URI part) | Forwards `/api/...` and `/ocr/parse` unchanged. The variables make nginx look up names through Docker DNS (`resolver 127.0.0.11`) on each request. | `POST /ocr/parse` with an unreadable image returns the mock's `422`, and nginx logs the upstream as `http://…:9100/ocr/parse`. After `docker compose up -d --force-recreate api`, `/api/` still answers `200`. |
| `client_max_body_size` | `6m` | The API's own limit is 5 MB (`MAX_UPLOAD_BYTES`) with a JSON `413` that names it. nginx allows slightly more so that message reaches staff. | 1 MB: reaches the API (`422`, invalid CSV). 5.5 MB: the API's `413`. 7 MB: nginx's `413`. |
| `proxy_read_timeout` for `/api/` | `60s` | Export delivers inside the request and may retry for up to about 22 s. | Smoke-test exports finish in under 5 s, including a retried delivery. |
| `proxy_read_timeout` for `/ocr/` | `10s` | A healthy parse takes milliseconds. The mock delays some responses for 600 s, and callers should not wait that long. | A delayed parse returned `504` after 10.0 s. |

Health checks: `api` uses `/api/ready` (database query), the mocks use `/online`, and `nginx` uses `/nginx-health`. `start_interval: 1s` lets dependents start within a second of a service becoming healthy, without fixed sleeps.
