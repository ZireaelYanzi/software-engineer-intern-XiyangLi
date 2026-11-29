"""Produce the Module 2 recovery evidence against the running mock services.

The script starts the API itself (with throwaway databases) and kills it with
SIGKILL to simulate a worker crash. Run from the repository root:

    python q2_integration/verify_recovery.py ocr
        Clean OCR run versus a run killed part-way and then processed again.
        Needs the mock OCR service on :9100.

    python q2_integration/verify_recovery.py delivery --exports 15
        One export per approved case; checks /debug/deliveries for exactly one
        ingestion per export, including exports whose receipt was lost.
        Needs both mocks.

    python q2_integration/verify_recovery.py delivery --crash
        Kills the API while an export's delivery is waiting on a lost response,
        restarts it, and re-delivers. Start the account-opening mock with
        ONBOARDING_FAIL_RATE=0 ONBOARDING_LOST_RATE=1 so the first receipt is lost.
"""
import argparse
import collections
import os
import signal
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import httpx

REPO = Path(__file__).resolve().parents[1]
CSV = REPO / "data" / "account_applications.csv"
OCR = "http://localhost:9100"
ONBOARDING = "http://localhost:9200"


class Api:
    """The real API running as a separate process, so it can be killed like a crashed container."""

    def __init__(self, db_path: Path, port: int):
        """Start uvicorn on `port` with its own database, and wait until /api/health answers."""
        env = {**os.environ, "DATABASE_PATH": str(db_path), "LOG_LEVEL": "WARNING"}
        self.proc = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "app.main:app", "--port", str(port)],
            cwd=REPO / "q1_api", env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.http = httpx.Client(base_url=f"http://localhost:{port}", timeout=60)
        for _ in range(100):
            try:
                if self.http.get("/api/health").status_code == 200:
                    return
            except httpx.TransportError:
                time.sleep(0.1)
        raise RuntimeError("API did not start")

    def kill(self) -> float:
        """Stop the process with SIGKILL: no cleanup code runs, like a power cut. Returns the time of the kill."""
        self.proc.send_signal(signal.SIGKILL)
        self.proc.wait()
        return time.time()

    def stop(self) -> None:
        """Normal shutdown (SIGTERM)."""
        self.proc.terminate()
        self.proc.wait()

    def upload(self) -> int:
        return self.http.post("/api/batches", files={"file": (CSV.name, CSV.read_bytes())}).json()["id"]

    def process_and_wait(self, batch_id: int) -> dict:
        self.http.post(f"/api/batches/{batch_id}/process")
        while (batch := self.http.get(f"/api/batches/{batch_id}").json())["processing"]:
            time.sleep(0.2)
        return batch

    def cases(self, batch_id: int, status: str | None = None) -> list[dict]:
        params = {"page_size": 100, **({"status": status} if status else {})}
        return self.http.get(f"/api/batches/{batch_id}/cases", params=params).json()["items"]


def nonzero(counts: dict) -> dict:
    """Drop statuses with a count of 0, so printed counts stay short."""
    return {k: v for k, v in counts.items() if v}


def db_counts(db_path: Path) -> dict:
    """Read case counts per status straight from the SQLite file, without the API (used after the API is killed)."""
    with sqlite3.connect(db_path) as conn:
        return dict(conn.execute("SELECT status, COUNT(*) FROM cases GROUP BY status").fetchall())


def check_ocr(tmp: Path, port: int, kill_after: float) -> None:
    """Run the same batch twice: once cleanly, once killed with SIGKILL part-way and then processed again. Compare every case."""
    httpx.get(f"{OCR}/debug/reset")
    api = Api(tmp / "clean.db", port)
    batch = api.upload()
    print("clean run final counts:", nonzero(api.process_and_wait(batch)["status_counts"]))
    clean = {c["case_ref"]: (c["status"], c["ocr_fields"], c["ocr_error"]) for c in api.cases(batch)}
    api.stop()

    httpx.get(f"{OCR}/debug/reset")
    db_path = tmp / "interrupted.db"
    api = Api(db_path, port)
    batch = api.upload()
    api.http.post(f"/api/batches/{batch}/process")
    time.sleep(kill_after)
    killed_at = api.kill()
    print(f"interrupted run: API killed with SIGKILL {kill_after:g}s after /process; counts in the database:",
          db_counts(db_path))

    api = Api(db_path, port)
    print("after restart, before processing again:", nonzero(api.http.get(f"/api/batches/{batch}").json()["status_counts"]))
    print("after processing again:", nonzero(api.process_and_wait(batch)["status_counts"]))
    resumed = {c["case_ref"]: (c["status"], c["ocr_fields"], c["ocr_error"]) for c in api.cases(batch)}
    api.stop()

    requests = httpx.get(f"{OCR}/debug/requests").json()
    by_case = collections.defaultdict(list)
    for r in requests:
        by_case[r["case_id"]].append(r)
    # Cases the mock saw both before the kill and after the restart: the ones that were resent.
    resent = {ref: rs for ref, rs in by_case.items()
              if any(r["ts"] < killed_at for r in rs) and any(r["ts"] > killed_at for r in rs)}
    print(f"\n/debug/requests for the interrupted run: {len(requests)} attempts; "
          f"{len(resent)} cases were sent both before the kill and after the restart:")
    for ref, rs in sorted(resent.items()):
        trail = ", ".join(f"#{r['seq']} {r['outcome']}{' (killed)' if r['ts'] < killed_at else ''}" for r in rs)
        print(f"  {ref}: {trail}")

    differ = sorted(ref for ref in clean if clean[ref] != resumed.get(ref))
    print(f"\ncompared {len(clean)} cases (status, OCR fields, failure reason): "
          f"{len(clean) - len(differ)} identical, {len(differ)} different {differ}")


def check_delivery(tmp: Path, port: int, exports: int) -> None:
    """Approve and export one case at a time, then check the mock's records: every export must be ingested exactly once."""
    httpx.get(f"{ONBOARDING}/debug/reset")
    api = Api(tmp / "delivery.db", port)
    batch = api.upload()
    api.process_and_wait(batch)
    results = []
    for case in api.cases(batch, "ocr_done")[:exports]:
        for stage in (1, 2):
            api.http.post(f"/api/cases/{case['id']}/review", json={"stage": stage, "decision": "approve"})
        start = time.monotonic()
        results.append((api.http.post(f"/api/batches/{batch}/export").json(), time.monotonic() - start))
    api.stop()

    deliveries = httpx.get(f"{ONBOARDING}/debug/deliveries").json()
    per_key = collections.Counter(d["idempotency_key"] for d in deliveries)
    print(f"{len(results)} exports; /debug/deliveries has {len(deliveries)} records")
    for export, seconds in results:
        receipt = export["receipt"] or {}
        print(f"  {export['idempotency_key']}: {export['delivery_status']}, our attempts {export['delivery_attempts']}, "
              f"deduplicated {receipt.get('deduplicated', False)}, ingestions {per_key[export['idempotency_key']]}, "
              f"{seconds:.2f}s")
    print("every export ingested exactly once:",
          all(per_key[e["idempotency_key"]] == 1 for e, _ in results) and len(deliveries) == len(results))


def check_delivery_crash(tmp: Path, port: int) -> None:
    """Kill the API while a delivery waits on a lost reply, restart it, re-deliver, and check the file was ingested once."""
    httpx.get(f"{ONBOARDING}/debug/reset")
    db_path = tmp / "crash.db"
    api = Api(db_path, port)
    batch = api.upload()
    api.process_and_wait(batch)
    case = api.cases(batch, "ocr_done")[0]
    for stage in (1, 2):
        api.http.post(f"/api/cases/{case['id']}/review", json={"stage": stage, "decision": "approve"})

    def export_request():
        try:
            api.http.post(f"/api/batches/{batch}/export")
        except httpx.TransportError:
            pass  # the API is killed while this request waits

    threading.Thread(target=export_request, daemon=True).start()
    time.sleep(1.0)  # the first attempt is ingested, then its receipt is delayed
    api.kill()
    with sqlite3.connect(db_path) as conn:
        row = conn.execute("SELECT id, idempotency_key, delivery_status, receipt FROM exports").fetchone()
    print(f"API killed during delivery; export row: id={row[0]} key={row[1]} status={row[2]} receipt={row[3]}")
    print("/debug/deliveries after the kill:", httpx.get(f"{ONBOARDING}/debug/deliveries").json())

    api = Api(db_path, port)
    export = api.http.post(f"/api/exports/{row[0]}/deliver").json()
    api.stop()
    print(f"after restart, POST /api/exports/{row[0]}/deliver: {export['delivery_status']}, receipt {export['receipt']}")
    print("/debug/deliveries after re-delivery:", httpx.get(f"{ONBOARDING}/debug/deliveries").json())


def main() -> None:
    """Parse the command-line options and run the chosen check in a temporary folder that is deleted afterwards."""
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("check", choices=["ocr", "delivery"])
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--kill-after", type=float, default=1.0, help="seconds between /process and SIGKILL")
    parser.add_argument("--exports", type=int, default=15)
    parser.add_argument("--crash", action="store_true", help="kill the API during a delivery, then re-deliver")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        if args.check == "ocr":
            check_ocr(Path(tmp), args.port, args.kill_after)
        elif args.crash:
            check_delivery_crash(Path(tmp), args.port)
        else:
            check_delivery(Path(tmp), args.port, args.exports)


if __name__ == "__main__":
    main()
