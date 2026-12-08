#!/usr/bin/env bash
# Prove the PRODUCTION install boots on its own.
#
# A dependency that only the development environment happened to provide
# (a test tool, a transitive of Playwright) would pass every test here and
# fail on Render. So: a clean virtualenv, ONLY requirements.txt, `pip check`,
# then uvicorn in production mode with dummy keys, one request to /healthz
# (no provider, no cache, no I/O — exactly what Render's health check does),
# expect 200, stop.
#
# Usage: scripts/check_prod_install.sh [python]     (default: python3)
# Exit status is non-zero on any failed step. Needs network for pip.
set -euo pipefail

PY="${1:-python3}"
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
WORK="$(mktemp -d)"
PORT="${PORT:-8799}"
trap 'kill "${SERVER_PID:-}" 2>/dev/null || true; rm -rf "$WORK"' EXIT

echo "== python: $("$PY" --version)"
"$PY" -m venv "$WORK/venv"
"$WORK/venv/bin/pip" install --quiet --upgrade pip
echo "== pip install -r requirements.txt (production set only)"
"$WORK/venv/bin/pip" install --quiet -r "$ROOT/requirements.txt"
echo "== pip check"
"$WORK/venv/bin/pip" check
echo "== installed:"
"$WORK/venv/bin/pip" freeze | sed 's/^/   /'
for tool in pytest playwright; do
  if "$WORK/venv/bin/pip" show "$tool" >/dev/null 2>&1; then
    echo "!! $tool is installed by the production requirements"; exit 1
  fi
done

echo "== uvicorn app.main:app, APP_ENV=production, dummy keys"
cd "$ROOT"
env -i PATH="$PATH" HOME="$HOME" \
    APP_ENV=production DUFFEL_API_KEY=dummy-duffel-key ORS_API_KEY=dummy-ors-key \
    "$WORK/venv/bin/python" -m uvicorn app.main:app --port "$PORT" --log-level warning \
    > "$WORK/server.log" 2>&1 &
SERVER_PID=$!

for _ in $(seq 1 40); do
  if "$WORK/venv/bin/python" - "$PORT" <<'PY'
import sys, urllib.request
try:
    with urllib.request.urlopen(f"http://127.0.0.1:{sys.argv[1]}/healthz", timeout=1) as r:
        sys.exit(0 if r.status == 200 else 1)
except Exception:
    sys.exit(1)
PY
  then
    echo "== GET /healthz -> 200"
    kill "$SERVER_PID"; wait "$SERVER_PID" 2>/dev/null || true
    echo "== OK: the production install boots"
    exit 0
  fi
  if ! kill -0 "$SERVER_PID" 2>/dev/null; then
    echo "!! the server exited before answering:"; cat "$WORK/server.log"; exit 1
  fi
  sleep 0.5
done
echo "!! /healthz did not answer 200 within 20 s:"; cat "$WORK/server.log"; exit 1
