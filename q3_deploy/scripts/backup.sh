#!/usr/bin/env bash
# Back up the API's SQLite database while the system is running, keeping the 7
# most recent backups. Run from q3_deploy/:  bash scripts/backup.sh
# Optional: BACKUP_DIR (default backups/) and KEEP (default 7).
set -euo pipefail
cd "$(dirname "$0")/.."

BACKUP_DIR=${BACKUP_DIR:-backups}
KEEP=${KEEP:-7}
mkdir -p "$BACKUP_DIR"
target="$BACKUP_DIR/app-$(date -u +%Y%m%dT%H%M%SZ).db"
partial="$target.partial"
trap 'rm -f "$partial"' EXIT

# SQLite's online backup API takes a consistent snapshot while the API keeps
# working. Copying the file instead could catch a half-written page or miss
# changes still in the WAL file. The snapshot is integrity-checked inside the
# api container and streamed to the host on stdout.
docker compose exec -T api python - > "$partial" <<'PY'
import os, sqlite3, sys, tempfile

with tempfile.NamedTemporaryFile(suffix=".db") as tmp:
    source = sqlite3.connect(os.environ["DATABASE_PATH"])
    snapshot = sqlite3.connect(tmp.name)
    source.backup(snapshot)
    source.close()
    check = snapshot.execute("PRAGMA integrity_check").fetchone()[0]
    snapshot.close()
    if check != "ok":
        sys.exit(f"integrity check failed: {check}")
    with open(tmp.name, "rb") as f:
        sys.stdout.buffer.write(f.read())
PY
[[ -s $partial ]] || { echo "backup failed: no data received" >&2; exit 1; }
mv "$partial" "$target"
echo "backup written: $target ($(wc -c < "$target" | tr -d ' ') bytes)"

# Names sort by timestamp, so everything after the newest $KEEP is older.
ls -1 "$BACKUP_DIR"/app-*.db | sort -r | tail -n "+$((KEEP + 1))" | while read -r old; do
  rm -f -- "$old"
  echo "removed old backup: $old"
done
