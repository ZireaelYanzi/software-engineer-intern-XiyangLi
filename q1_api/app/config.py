"""Runtime settings, read from environment variables at startup."""
import os
from dataclasses import dataclass
from pathlib import Path

# Local default: q1_api/app.db (ignored by Git). Docker sets DATABASE_PATH.
DEFAULT_DATABASE_PATH = Path(__file__).resolve().parent.parent / "app.db"


@dataclass(frozen=True)
class Settings:
    database_path: str
    max_upload_bytes: int


def load_settings() -> Settings:
    return Settings(
        database_path=os.environ.get("DATABASE_PATH", str(DEFAULT_DATABASE_PATH)),
        max_upload_bytes=int(os.environ.get("MAX_UPLOAD_BYTES", str(5 * 1024 * 1024))),
    )
