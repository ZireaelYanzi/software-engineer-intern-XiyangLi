"""HTTP POST with a per-attempt timeout and bounded exponential backoff.

Used by both external clients. Timeouts, connection errors, and 5xx responses
are retried; any other response is returned to the caller to interpret.
"""
import logging
import time
from dataclasses import dataclass

import httpx

from .config import RetryPolicy

log = logging.getLogger(__name__)


@dataclass
class RetryOutcome:
    response: httpx.Response | None  # first non-5xx response, or None if every attempt failed
    attempts: int
    last_error: str


def post_with_retries(
    url: str,
    policy: RetryPolicy,
    label: str,
    transport: httpx.BaseTransport | None = None,
    **request,
) -> RetryOutcome:
    last_error = ""
    with httpx.Client(timeout=policy.timeout_seconds, transport=transport) as client:
        for attempt in range(1, policy.max_attempts + 1):
            try:
                response = client.post(url, **request)
            except httpx.TimeoutException:
                last_error = f"no response within {policy.timeout_seconds:g}s"
            except httpx.TransportError as exc:
                last_error = f"cannot reach {url}: {exc}"
            else:
                if response.status_code < 500:
                    return RetryOutcome(response, attempt, "")
                last_error = f"HTTP {response.status_code}: {error_message(response)}"

            log.warning("%s attempt=%d/%d failed: %s", label, attempt, policy.max_attempts, last_error)
            if attempt < policy.max_attempts:
                time.sleep(policy.backoff_seconds * 2 ** (attempt - 1))
    return RetryOutcome(None, policy.max_attempts, last_error)


def error_message(response: httpx.Response) -> str:
    """The service's `error` field if it sent one, else the start of the body."""
    try:
        body = response.json()
    except ValueError:
        return response.text[:200]
    if isinstance(body, dict) and "error" in body:
        return str(body["error"])
    return response.text[:200]
