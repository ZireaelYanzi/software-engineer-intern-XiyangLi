#!/usr/bin/env bash
# Back up the API's SQLite database while the system is running, keeping the 7
# most recent backups. Run from q3_deploy/:  bash scripts/backup.sh
# Optional: BACKUP_DIR (default backups/) and KEEP (default 7).

# Stop at the first failing command (-e), on any unset variable (-u), and when
# any command in a pipeline fails, not just the last one (-o pipefail).
set -euo pipefail
# Run from q3_deploy/ wherever the script was started, so relative paths work.
cd "$(dirname "$0")/.."

# ${VAR:-default}: use $VAR if set, else the default.
BACKUP_DIR=${BACKUP_DIR:-backups}
KEEP=${KEEP:-7}
mkdir -p "$BACKUP_DIR"
# Timestamped name in UTC, for example backups/app-20261128T111105Z.db.
target="$BACKUP_DIR/app-$(date -u +%Y%m%dT%H%M%SZ).db"
# Write to a temporary name first and rename only when complete, so an
# interrupted backup never looks like a good one.
partial="$target.partial"
# On exit (success or failure), delete the partial file if it is still there.
trap 'rm -f "$partial"' EXIT

# SQLite's online backup API takes a consistent snapshot while the API keeps
# working. Copying the file instead could catch a half-written page or miss
# changes still in the WAL file. The snapshot is integrity-checked inside the
# api container and streamed to the host on stdout.
#
# `exec -T api python -` runs Python inside the running api container, reading
# the program from stdin (the <<'PY' ... PY block below). -T turns off the
# terminal so the binary output passes through cleanly into "$partial".
docker compose exec -T api python - > "$partial" <<'PY'
import os, sqlite3, sys, tempfile

with tempfile.NamedTemporaryFile(suffix=".db") as tmp:
    source = sqlite3.connect(os.environ["DATABASE_PATH"])
    snapshot = sqlite3.connect(tmp.name)
    source.backup(snapshot)  # copies every page, including changes still in the WAL file
    source.close()
    check = snapshot.execute("PRAGMA integrity_check").fetchone()[0]
    snapshot.close()
    if check != "ok":
        sys.exit(f"integrity check failed: {check}")
    with open(tmp.name, "rb") as f:
        sys.stdout.buffer.write(f.read())
PY
# -s: the file exists and is not empty.
[[ -s $partial ]] || { echo "backup failed: no data received" >&2; exit 1; }
mv "$partial" "$target"
echo "backup written: $target ($(wc -c < "$target" | tr -d ' ') bytes)"

# Retention. Names sort by timestamp, so everything after the newest $KEEP is older.
# sort -r puts the newest first; tail -n +8 prints from line 8 on, i.e. all but the newest 7.
ls -1 "$BACKUP_DIR"/app-*.db | sort -r | tail -n "+$((KEEP + 1))" | while read -r old; do
  rm -f -- "$old"
  echo "removed old backup: $old"
done
