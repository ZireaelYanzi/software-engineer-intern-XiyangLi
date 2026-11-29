# API image (Compose service `api`). Compose builds it with the repository root
# as the context, so COPY paths start there. /.dockerignore limits that context.
#
# A Dockerfile is a recipe: each instruction adds a layer to the image. Docker
# caches layers, so instructions that change rarely (installing dependencies)
# come before ones that change often (copying the code). Editing the code then
# rebuilds only the last layers.

# Official Python image, "slim" variant: Debian with just enough to run Python.
FROM python:3.12-slim

# PYTHONDONTWRITEBYTECODE: do not write .pyc files into the image.
# PYTHONUNBUFFERED: print log lines immediately, so `docker compose logs` is live.
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1
# Working folder inside the image; later relative paths start here.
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
# Not running as root limits what an attacker could do if the API were compromised.
RUN useradd --system --uid 10001 --no-create-home app \
    && mkdir /data && chown app /data
USER app

# Documents the port the API listens on inside the container. Only nginx is
# published to the host (see docker-compose.yml); the API is reached through it.
EXPOSE 8000
# One process: OCR runs are tracked in that process's memory (see q1_api/app/ocr.py).
# --host 0.0.0.0 accepts connections from other containers, not only from inside this one.
CMD ["uvicorn", "app.main:app", "--app-dir", "q1_api", "--host", "0.0.0.0", "--port", "8000"]
