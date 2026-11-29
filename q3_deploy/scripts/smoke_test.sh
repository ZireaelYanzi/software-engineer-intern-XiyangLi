#!/usr/bin/env bash
# Drives one batch end to end through nginx and prints each step:
# upload -> OCR -> stage 1 and stage 2 review -> export -> delivery.
# Run from q3_deploy/ after `docker compose up --build`:  bash scripts/smoke_test.sh
# Uses NGINX_PORT from .env; set BASE=http://host:port to override. Needs curl and python3.
#
# A "smoke test" is a quick check that the whole system works together. It
# prints "SMOKE TEST PASSED" at the end, or stops at the first failed step.
set -euo pipefail
cd "$(dirname "$0")/.."

# Read the port from .env: sed prints the value after "NGINX_PORT=" on matching lines.
port=$(sed -n 's/^NGINX_PORT=//p' .env 2>/dev/null | tail -n 1)
BASE=${BASE:-http://localhost:${port:-8080}}
CSV=../data/account_applications.csv

step() { printf '\n== %s\n' "$*"; }
fail() { echo "SMOKE TEST FAILED: $*" >&2; exit 1; }
# pyjson CODE: run Python CODE with the JSON from stdin bound to `d`; c(d) gives non-zero status counts.
# Bash cannot parse JSON on its own, so each field is read with a one-line Python snippet.
pyjson() {
  python3 -c "import json, sys; d = json.load(sys.stdin)
c = lambda b: {k: v for k, v in b['status_counts'].items() if v}
$1"
}
# call METHOD PATH [curl options]: print the response body, or stop on HTTP >= 400.
call() {
  local method=$1 path=$2 out status
  shift 2
  # -w appends a newline and the status code after the body, so both come back in one string.
  out=$(curl -sS -X "$method" "$BASE$path" -w $'\n%{http_code}' "$@") || fail "$method $path: no response"
  status=${out##*$'\n'}  # the text after the last newline: the status code
  [[ $status -lt 400 ]] || fail "$method $path returned HTTP $status: ${out%$'\n'*}"
  printf '%s' "${out%$'\n'*}"  # the text before the last newline: the body
}

step "Wait until $BASE/api/ready reports ready"
for attempt in $(seq 1 60); do
  if curl -fsS "$BASE/api/ready" > /dev/null 2>&1; then break; fi
  if [[ $attempt -eq 60 ]]; then fail "API not ready after 60 s"; fi
  sleep 1
done
call GET /api/ready | pyjson 'print("  api:", d["status"])'

# The OCR mock always refuses images named *badscan* with 422, so a 422 proves the
# request travelled through nginx's /ocr/ route to the mock with its path intact.
step "nginx forwards /ocr/parse to the OCR service unchanged"
status=$(curl -sS -o /dev/null -w '%{http_code}' -X POST "$BASE/ocr/parse" \
  -H 'Content-Type: application/json' -d '{"case_id": "SMOKE", "image_ref": "smoke_badscan.jpg"}')
[[ $status == 422 ]] || fail "POST /ocr/parse returned $status; expected the OCR mock's 422 for an unreadable scan"
echo "  POST /ocr/parse -> 422 from mock_ocr (deliberately unreadable test image)"

step "Upload $CSV"
# -F "file=@path" sends the file as a multipart form field named "file".
batch=$(call POST /api/batches -F "file=@$CSV")
batch_id=$(pyjson 'print(d["id"])' <<< "$batch")
pyjson 'print("  batch", d["id"], "|", d["accepted_count"], "accepted,", d["rejected_count"], "rejected")' <<< "$batch"

step "Start OCR (the request returns before OCR finishes)"
call POST "/api/batches/$batch_id/process" | pyjson 'print("  processing:", d["processing"], c(d))'

step "Wait for OCR to finish"
for attempt in $(seq 1 120); do
  batch=$(call GET "/api/batches/$batch_id")
  pyjson 'print("  processing:", d["processing"], c(d))' <<< "$batch"
  if [[ $(pyjson 'print(d["processing"])' <<< "$batch") == False ]]; then break; fi
  if [[ $attempt -eq 120 ]]; then fail "OCR still running after 240 s"; fi
  sleep 2
done

# Pick the first case that OCR read successfully.
case_id=$(call GET "/api/batches/$batch_id/cases?status=ocr_done&page_size=1" \
  | pyjson 'print(d["items"][0]["id"] if d["items"] else "")')
[[ -n $case_id ]] || fail "batch $batch_id has no ocr_done case to review"

step "Approve case $case_id at stage 1 and stage 2"
for stage in 1 2; do
  call POST "/api/cases/$case_id/review" -H 'Content-Type: application/json' \
    -d "{\"stage\": $stage, \"decision\": \"approve\"}" | pyjson 'print("  ", d["case_ref"], "->", d["status"])'
done

step "Export and deliver to the account-opening service"
export=$(call POST "/api/batches/$batch_id/export")
pyjson 'print("  ", d["file_name"], "|", d["case_count"], "case | delivery", d["delivery_status"],
      "after", d["delivery_attempts"], "attempt(s)")' <<< "$export"
[[ $(pyjson 'print(d["delivery_status"])' <<< "$export") == delivered ]] || fail "delivery not confirmed: $export"
pyjson 'r = d["receipt"]; print("   receipt", r["delivery_id"], "| key", r["idempotency_key"],
      "| sha256", r["sha256"][:16] + "...")' <<< "$export"

step "Final batch counts"
call GET "/api/batches/$batch_id" | pyjson 'print("  ", c(d))'

printf '\nSMOKE TEST PASSED\n'
