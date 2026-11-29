"""Runtime settings, read from environment variables at startup.

Why environment variables: the same code runs on a laptop (defaults below),
in Docker (values from q3_deploy/.env), and in tests (conftest.py sets them),
without editing any Python file. `load_settings()` is called once, when the
app starts (see `lifespan` in main.py), and the result is stored on
`app.state.settings` for every request to read.
"""
import os
from dataclasses import dataclass
from pathlib import Path

# Local default: q1_api/app.db (ignored by Git). Docker sets DATABASE_PATH.
# __file__ is this file (q1_api/app/config.py); .parent is app/, .parent.parent is q1_api/.
DEFAULT_DATABASE_PATH = Path(__file__).resolve().parent.parent / "app.db"


# `frozen=True` makes instances read-only: once settings are loaded, no code can
# change them by accident halfway through a run.
@dataclass(frozen=True)
class RetryPolicy:
    """How to call an unreliable external service (used by http_retry.post_with_retries)."""

    timeout_seconds: float  # per attempt: give up on one request after this long
    max_attempts: int  # including the first attempt, so 6 means 1 try + 5 retries
    backoff_seconds: float  # wait after the first failure; doubles after each further failure


@dataclass(frozen=True)
class Settings:
    """Every setting the application reads. One instance per running app."""

    database_path: str  # SQLite file
    seed_csv_path: str  # CSV imported as the first batch when the database is empty; "" disables it
    max_upload_bytes: int  # largest CSV accepted by POST /api/batches (larger gets HTTP 413)
    ocr_url: str  # full URL of the OCR service's parse endpoint
    ocr_retry: RetryPolicy
    ocr_concurrency: int  # how many cases are sent to OCR at the same time
    onboarding_url: str  # full URL of the account-opening service's ingest endpoint
    onboarding_retry: RetryPolicy


def _env(name: str, default: str) -> str:
    """Return environment variable `name`, or `default` when it is not set."""
    return os.environ.get(name, default)


def _retry_policy(prefix: str, timeout: str, attempts: str, backoff: str) -> RetryPolicy:
    """Build a RetryPolicy from <PREFIX>_TIMEOUT_SECONDS, <PREFIX>_MAX_ATTEMPTS and <PREFIX>_BACKOFF_SECONDS."""
    return RetryPolicy(
        timeout_seconds=float(_env(f"{prefix}_TIMEOUT_SECONDS", timeout)),
        # max(1, ...) guarantees at least one attempt, even if someone sets 0.
        max_attempts=max(1, int(_env(f"{prefix}_MAX_ATTEMPTS", attempts))),
        backoff_seconds=float(_env(f"{prefix}_BACKOFF_SECONDS", backoff)),
    )


def load_settings() -> Settings:
    """Read every setting from the environment, falling back to local-development defaults."""
    return Settings(
        database_path=_env("DATABASE_PATH", str(DEFAULT_DATABASE_PATH)),
        seed_csv_path=_env("SEED_CSV_PATH", ""),
        max_upload_bytes=int(_env("MAX_UPLOAD_BYTES", str(5 * 1024 * 1024))),  # 5 MB
        ocr_url=_env("OCR_URL", "http://localhost:9100/ocr/parse"),
        # Defaults come from measurements of the mocks; see REFLECTION.md section 2.
        # About 30% of OCR attempts fail, so 6 attempts all failing is about 0.3**6, under 0.1%.
        # Healthy replies take milliseconds, so 3 s is a generous per-attempt timeout.
        ocr_retry=_retry_policy("OCR", timeout="3", attempts="6", backoff="0.5"),
        ocr_concurrency=max(1, int(_env("OCR_CONCURRENCY", "5"))),
        onboarding_url=_env("ONBOARDING_URL", "http://localhost:9200/ingest"),
        onboarding_retry=_retry_policy("ONBOARDING", timeout="3", attempts="5", backoff="0.5"),
    )
