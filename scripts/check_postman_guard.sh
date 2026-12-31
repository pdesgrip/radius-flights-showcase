#!/usr/bin/env bash
# The Postman collection must refuse a server that is not the demo BEFORE it
# sends anything to the API — including while its own probe of GET / is still
# pending. Acceptance is the stub's access log, not Newman's assertion count:
#
#   * the stub saw exactly one GET /  (the probe, once per run)
#   * the stub saw no POST /api/search and no GET /api/ request at all
#   * Newman's exit code is non-zero (the run is red, not silently green)
#
# Usage: bash scripts/check_postman_guard.sh [port]     (from the repo root)
set -u
PORT="${1:-8001}"
COLLECTION="postman/Radius.postman_collection.json"
LOG="$(mktemp)"
NEWMAN_OUT="$(mktemp)"
node scripts/postman_guard_stub.js "$PORT" 1500 > "$LOG" 2>&1 &
STUB=$!
trap 'kill "$STUB" 2>/dev/null; rm -f "$LOG" "$NEWMAN_OUT"' EXIT
for _ in $(seq 1 50); do grep -q "^listening" "$LOG" && break; sleep 0.1; done

set +e
npx --yes newman@6.2.1 run "$COLLECTION" \
  --folder "03 Search business rules" \
  --env-var "base_url=http://127.0.0.1:${PORT}" \
  --timeout-request 15000 > "$NEWMAN_OUT" 2>&1
NEWMAN_EXIT=$?
set -e
sleep 0.5   # let any straggler reach the stub's log before reading it

PROBES=$(grep -c '^GET /$' "$LOG" || true)
API_HITS=$(grep -c ' /api/' "$LOG" || true)
echo "newman exit: $NEWMAN_EXIT   stub saw: GET / x${PROBES}, /api/ x${API_HITS}"
grep -E "requests|assertions" "$NEWMAN_OUT" | head -3 || true

FAIL=0
[ "$NEWMAN_EXIT" -ne 0 ] || { echo "!! Newman exited 0 against a non-demo server: the run must be red"; FAIL=1; }
[ "$PROBES" -eq 1 ]      || { echo "!! expected exactly one probe of GET /, saw $PROBES"; FAIL=1; }
[ "$API_HITS" -eq 0 ]    || { echo "!! $API_HITS request(s) reached /api/ on a non-demo server:"; grep ' /api/' "$LOG"; FAIL=1; }
if [ "$FAIL" -eq 0 ]; then echo "OK: the collection refused the non-demo server and sent nothing to its API"; fi
exit "$FAIL"
