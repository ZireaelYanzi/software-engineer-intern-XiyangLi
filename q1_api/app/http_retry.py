"""HTTP POST with a per-attempt timeout and bounded exponential backoff.

Used by both external clients. Timeouts, connection errors, and 5xx responses
are retried; any other response is returned to the caller to interpret.

Why these and only these:
- Timeout: the OCR mock sometimes never answers (it delays 600 s), and the
  account-opening mock sometimes loses its reply. Waiting longer will not help;
  a new attempt usually will.
- Connection error: the service may be restarting.
- 5xx (500, 502, 503, ...): a server-side fault that is often temporary.
- 4xx (400, 422, ...) is NOT retried: the server understood the request and
  refused it, so sending the same request again gets the same answer.

Example with the OCR policy (3 s timeout, 6 attempts, 0.5 s backoff):
  attempt 1 fails -> wait 0.5 s -> attempt 2 fails -> wait 1 s -> attempt 3
  fails -> wait 2 s -> ... -> attempt 6 fails -> give up.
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
    attempts: int  # how many attempts were used
    last_error: str  # why the last failed attempt failed ("" on success)


def post_with_retries(
    url: str,
    policy: RetryPolicy,
    label: str,
    transport: httpx.BaseTransport | None = None,
    **request,
) -> RetryOutcome:
    """POST to `url` until a non-5xx response arrives or `policy.max_attempts` is used up.

    `label` identifies the call in log lines (e.g. "ocr case_ref=APPL-2026-0004").
    `transport` lets tests replace the network with httpx.MockTransport.
    `**request` is passed to httpx unchanged (json=..., content=..., headers=...).
    """
    last_error = ""
    # One client for all attempts. `timeout` applies to each attempt separately.
    with httpx.Client(timeout=policy.timeout_seconds, transport=transport) as client:
        for attempt in range(1, policy.max_attempts + 1):
            try:
                response = client.post(url, **request)
            except httpx.TimeoutException:
                last_error = f"no response within {policy.timeout_seconds:g}s"
            except httpx.TransportError as exc:  # connection refused, DNS failure, connection reset, ...
                last_error = f"cannot reach {url}: {exc}"
            else:
                # The `else` branch runs only when no exception was raised: a response arrived.
                if response.status_code < 500:
                    return RetryOutcome(response, attempt, "")  # success, or a 4xx for the caller to handle
                last_error = f"HTTP {response.status_code}: {error_message(response)}"

            log.warning("%s attempt=%d/%d failed: %s", label, attempt, policy.max_attempts, last_error)
            if attempt < policy.max_attempts:
                # Exponential backoff: 0.5 s, 1 s, 2 s, 4 s, ... Waiting longer each time
                # gives a struggling service room to recover instead of hammering it.
                time.sleep(policy.backoff_seconds * 2 ** (attempt - 1))
    return RetryOutcome(None, policy.max_attempts, last_error)


def error_message(response: httpx.Response) -> str:
    """The service's `error` field if it sent one, else the start of the body."""
    # Both mocks send errors as JSON like {"error": "internal OCR engine error (transient)"}.
    try:
        body = response.json()
    except ValueError:  # the body is not JSON
        return response.text[:200]
    if isinstance(body, dict) and "error" in body:
        return str(body["error"])
    return response.text[:200]
