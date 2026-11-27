"""Runtime settings, read from environment variables at startup."""
import os
from dataclasses import dataclass
from pathlib import Path

# Local default: q1_api/app.db (ignored by Git). Docker sets DATABASE_PATH.
DEFAULT_DATABASE_PATH = Path(__file__).resolve().parent.parent / "app.db"


@dataclass(frozen=True)
class RetryPolicy:
    timeout_seconds: float  # per attempt
    max_attempts: int  # including the first attempt
    backoff_seconds: float  # wait after the first failure; doubles after each further failure


@dataclass(frozen=True)
class Settings:
    database_path: str
    seed_csv_path: str  # CSV imported as the first batch when the database is empty; "" disables it
    max_upload_bytes: int
    ocr_url: str
    ocr_retry: RetryPolicy
    ocr_concurrency: int
    onboarding_url: str
    onboarding_retry: RetryPolicy


def _env(name: str, default: str) -> str:
    return os.environ.get(name, default)


def _retry_policy(prefix: str, timeout: str, attempts: str, backoff: str) -> RetryPolicy:
    return RetryPolicy(
        timeout_seconds=float(_env(f"{prefix}_TIMEOUT_SECONDS", timeout)),
        max_attempts=max(1, int(_env(f"{prefix}_MAX_ATTEMPTS", attempts))),
        backoff_seconds=float(_env(f"{prefix}_BACKOFF_SECONDS", backoff)),
    )


def load_settings() -> Settings:
    return Settings(
        database_path=_env("DATABASE_PATH", str(DEFAULT_DATABASE_PATH)),
        seed_csv_path=_env("SEED_CSV_PATH", ""),
        max_upload_bytes=int(_env("MAX_UPLOAD_BYTES", str(5 * 1024 * 1024))),
        ocr_url=_env("OCR_URL", "http://localhost:9100/ocr/parse"),
        # Defaults come from measurements of the mocks; see REFLECTION.md section 2.
        ocr_retry=_retry_policy("OCR", timeout="3", attempts="6", backoff="0.5"),
        ocr_concurrency=max(1, int(_env("OCR_CONCURRENCY", "5"))),
        onboarding_url=_env("ONBOARDING_URL", "http://localhost:9200/ingest"),
        onboarding_retry=_retry_policy("ONBOARDING", timeout="3", attempts="5", backoff="0.5"),
    )
