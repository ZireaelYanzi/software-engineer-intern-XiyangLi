"""Measure the mock services' observed outcome rates and response times.

Start both mocks from the repository root with their default settings, then run:

    python q2_integration/measure_mocks.py

OCR requests use readable images only. A request with no response within the
client timeout counts as a hang (the mock delays hangs by 600 s by default).
Account-opening requests each use a new idempotency key; every timed-out key is
then retried once to check whether the file was ingested before the delay.
The script resets and then reads /debug/requests and /debug/deliveries to
cross-check what the services recorded.
"""
import argparse
import collections
import statistics
import time
import uuid
from concurrent.futures import ThreadPoolExecutor

import httpx


def timed_post(url: str, timeout: float, **request) -> tuple[str, float, httpx.Response | None]:
    """POST once and return (outcome, seconds taken, response). The outcome is the status code, or 'timeout' if no reply came in time."""
    start = time.perf_counter()
    try:
        response = httpx.post(url, timeout=timeout, **request)
        return str(response.status_code), time.perf_counter() - start, response
    except httpx.TimeoutException:
        return "timeout", time.perf_counter() - start, None


def latency_ms(seconds: list[float]) -> str:
    """Summarise response times: median (p50), 99th percentile (p99), and the slowest, in milliseconds."""
    if not seconds:
        return "n/a"
    ms = sorted(s * 1000 for s in seconds)
    pick = lambda q: ms[min(len(ms) - 1, int(q * len(ms)))]  # noqa: E731
    return f"p50 {statistics.median(ms):.1f} ms, p99 {pick(0.99):.1f} ms, max {ms[-1]:.1f} ms"


def rates(counter: collections.Counter, total: int) -> str:
    """Format counts as 'name n (percent)', for example '200 705 (70.5%)'."""
    return ", ".join(f"{name} {n} ({n / total:.1%})" for name, n in sorted(counter.items()))


def measure_ocr(base: str, n: int, timeout: float, workers: int) -> None:
    """Send n parse requests for readable images and report outcome rates, latency, and the chance that a given number of attempts all fail."""
    httpx.get(f"{base}/debug/reset")
    url = f"{base}/ocr/parse"
    with ThreadPoolExecutor(workers) as pool:
        results = list(pool.map(
            lambda i: timed_post(url, timeout, json={"case_id": f"M-{i}", "image_ref": f"id_scan_{i % 50:04d}.jpg"}),
            range(n)))
    client_view = collections.Counter(outcome for outcome, _, _ in results)
    server_view = collections.Counter(r["outcome"] for r in httpx.get(f"{base}/debug/requests").json())
    answered = [seconds for outcome, seconds, _ in results if outcome != "timeout"]
    print(f"OCR: {n} requests, client timeout {timeout:g}s, {workers} concurrent")
    print(f"  client saw:   {rates(client_view, n)}")
    print(f"  mock logged:  {rates(server_view, n)}")
    print(f"  answered responses (200 and 500): {latency_ms(answered)}")
    failed = (client_view["500"] + client_view["timeout"]) / n
    print(f"  transient failure rate per attempt: {failed:.1%}")
    # Attempts fail independently, so k attempts all fail with probability failed ** k.
    # A batch fails if any of its 38 readable cases does: 1 - (1 - per_case) ** 38.
    for attempts in (3, 4, 5, 6, 7):
        per_case = failed ** attempts
        print(f"    {attempts} attempts -> P(exhausted) {per_case:.3%} per case, "
              f"{1 - (1 - per_case) ** 38:.1%} per 38-readable-case batch")


def measure_onboarding(base: str, n: int, timeout: float, workers: int) -> None:
    """Deliver n files under new keys, then retry each timed-out key once to show the file had been ingested before the reply was lost."""
    httpx.get(f"{base}/debug/reset")
    url = f"{base}/ingest"

    def deliver(key: str):
        return timed_post(url, timeout, content=b"case_ref\nMEASURE\n",
                          headers={"Idempotency-Key": key, "X-File-Name": f"{key}.csv"})

    keys = [f"measure-{uuid.uuid4().hex[:12]}" for _ in range(n)]
    with ThreadPoolExecutor(workers) as pool:
        first = dict(zip(keys, pool.map(deliver, keys)))
    client_view = collections.Counter(outcome for outcome, _, _ in first.values())
    ingested = {d["idempotency_key"] for d in httpx.get(f"{base}/debug/deliveries").json()}

    timed_out = [k for k, (outcome, _, _) in first.items() if outcome == "timeout"]
    failed_500 = [k for k, (outcome, _, _) in first.items() if outcome == "500"]
    retries = [deliver(k) for k in timed_out]
    deduplicated = sum(1 for outcome, _, r in retries if outcome == "200" and r.json().get("deduplicated"))

    print(f"Account opening: {n} first deliveries with new keys, client timeout {timeout:g}s, {workers} concurrent")
    print(f"  client saw:   {rates(client_view, n)}")
    print(f"  ingested: {len(ingested)} keys; timed-out keys ingested anyway: "
          f"{sum(k in ingested for k in timed_out)}/{len(timed_out)}; "
          f"HTTP 500 keys ingested: {sum(k in ingested for k in failed_500)}/{len(failed_500)}")
    print(f"  retrying each timed-out key once: {deduplicated}/{len(timed_out)} returned the original receipt "
          f"(deduplicated); {latency_ms([s for _, s, _ in retries])}")
    print(f"  answered first responses: {latency_ms([s for o, s, _ in first.values() if o != 'timeout'])}")


def main() -> None:
    """Parse the command-line options and run both measurements."""
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--ocr", default="http://localhost:9100")
    parser.add_argument("--onboarding", default="http://localhost:9200")
    parser.add_argument("--ocr-requests", type=int, default=1000)
    parser.add_argument("--ingest-requests", type=int, default=300)
    parser.add_argument("--timeout", type=float, default=2.0)
    parser.add_argument("--workers", type=int, default=25)
    args = parser.parse_args()
    measure_ocr(args.ocr, args.ocr_requests, args.timeout, args.workers)
    print()
    measure_onboarding(args.onboarding, args.ingest_requests, args.timeout, args.workers)


if __name__ == "__main__":
    main()
