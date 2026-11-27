# API image (Compose service `api`). Compose builds it with the repository root
# as the context, so COPY paths start there. /.dockerignore limits that context.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1
WORKDIR /srv

# Runtime dependencies only: pytest is for the test suite.
COPY requirements.txt .
RUN grep -v '^pytest' requirements.txt > /tmp/runtime.txt \
    && pip install --no-cache-dir -r /tmp/runtime.txt \
    && rm /tmp/runtime.txt

COPY q1_api/app ./q1_api/app
# Imported as the first batch on an empty database when SEED_CSV_PATH points here.
COPY data/account_applications.csv ./data/account_applications.csv

# Unprivileged user that owns /data, where Compose mounts the database volume.
RUN useradd --system --uid 10001 --no-create-home app \
    && mkdir /data && chown app /data
USER app

EXPOSE 8000
# One process: OCR runs are tracked in that process's memory (see q1_api/app/ocr.py).
CMD ["uvicorn", "app.main:app", "--app-dir", "q1_api", "--host", "0.0.0.0", "--port", "8000"]
