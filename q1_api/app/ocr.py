"""OCR integration: parse each pending case's scan in a background thread.

No run state is stored in the database. A case stays `pending` until its final
OCR result is written, in one compare-and-set update, as `ocr_done` or
`ocr_failed`. If the process dies during a run, the unfinished cases are still
`pending`, and the next /process call sends them again. Parsing has no side
effects and returns the same fields for the same image, so resending is safe.
"""
import json
import logging
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

import httpx

from . import db, repository
from .config import Settings
from .http_retry import error_message, post_with_retries
from .state_machine import Action, InvalidTransition

log = logging.getLogger(__name__)

OCR_FIELDS = ("id_number", "full_name", "dob", "issue_date", "confidence")


@dataclass
class OcrResult:
    fields: dict | None  # parsed fields on success
    error: str | None  # reason on failure
    retryable: bool  # whether a later run could succeed (False for an unreadable scan)
    attempts: int


def parse_case(case: dict, settings: Settings, transport: httpx.BaseTransport | None = None) -> OcrResult:
    outcome = post_with_retries(
        settings.ocr_url,
        settings.ocr_retry,
        label=f"ocr case_ref={case['case_ref']}",
        transport=transport,
        json={"case_id": case["case_ref"], "image_ref": case["image_ref"]},
    )
    response, attempts = outcome.response, outcome.attempts
    if response is None:
        return OcrResult(None, f"retries exhausted after {attempts} attempts; last error: {outcome.last_error}",
                         True, attempts)
    if response.status_code == 200:
        fields = _parsed_fields(response)
        if fields is None:
            return OcrResult(None, "OCR response is missing expected fields", True, attempts)
        return OcrResult(fields, None, False, attempts)
    # 422 is an unreadable scan and 400 a malformed request: sending the same request again cannot help.
    return OcrResult(None, f"OCR rejected the scan (HTTP {response.status_code}): {error_message(response)}",
                     False, attempts)


def _parsed_fields(response: httpx.Response) -> dict | None:
    try:
        body = response.json()
    except ValueError:
        return None
    if not isinstance(body, dict) or any(f not in body for f in OCR_FIELDS):
        return None
    return {f: body[f] for f in OCR_FIELDS}


def store_result(conn, case_id: int, result: OcrResult) -> dict:
    if result.fields is not None:
        return repository.transition_case(
            conn, case_id, Action.OCR_SUCCEED, ocr_fields=json.dumps(result.fields), ocr_error=None,
            ocr_retryable=None, ocr_attempts=result.attempts,
        )
    return repository.transition_case(
        conn, case_id, Action.OCR_FAIL, ocr_error=result.error, ocr_retryable=int(result.retryable),
        ocr_attempts=result.attempts,
    )


class OcrProcessor:
    """Runs at most one OCR run per batch in this process, each in its own thread."""

    def __init__(self, settings: Settings):
        self.settings = settings
        self._running: set[int] = set()
        self._lock = threading.Lock()

    def is_running(self, batch_id: int) -> bool:
        with self._lock:
            return batch_id in self._running

    def start(self, batch_id: int, transport: httpx.BaseTransport | None = None) -> bool:
        """Start a run for the batch's pending cases. Returns False if one is already running."""
        with self._lock:
            if batch_id in self._running:
                return False
            self._running.add(batch_id)
        thread = threading.Thread(
            target=self._run, args=(batch_id, transport), name=f"ocr-batch-{batch_id}", daemon=True
        )
        thread.start()
        return True

    def _run(self, batch_id: int, transport: httpx.BaseTransport | None) -> None:
        try:
            conn = db.connect(self.settings.database_path)
            try:
                cases = repository.pending_cases(conn, batch_id)
            finally:
                conn.close()
            log.info("ocr batch=%d run started: %d pending cases", batch_id, len(cases))
            with ThreadPoolExecutor(self.settings.ocr_concurrency, thread_name_prefix="ocr") as pool:
                for case in cases:
                    pool.submit(self._process_case, case, transport)
            log.info("ocr batch=%d run finished", batch_id)
        except Exception:
            log.exception("ocr batch=%d run stopped; unfinished cases stay pending", batch_id)
        finally:
            with self._lock:
                self._running.discard(batch_id)

    def _process_case(self, case: dict, transport: httpx.BaseTransport | None) -> None:
        try:
            result = parse_case(case, self.settings, transport)
            conn = db.connect(self.settings.database_path)
            try:
                stored = store_result(conn, case["id"], result)
            finally:
                conn.close()
            log.info("ocr case_ref=%s status=%s attempts=%d%s", case["case_ref"], stored["status"],
                     result.attempts, f" error={result.error}" if result.error else "")
        except InvalidTransition as exc:  # another run already stored a result for this case
            log.info("ocr case_ref=%s result not stored: %s", case["case_ref"], exc.reason)
        except Exception:
            log.exception("ocr case_ref=%s interrupted; case stays pending", case["case_ref"])
