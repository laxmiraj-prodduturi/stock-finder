#!/usr/bin/env bash
# dev.sh — Start the API and UI servers locally for development.
#
#   ./scripts/dev.sh
#
# Starts:
#   API  http://127.0.0.1:8000  (FastAPI, reloads on code changes)
#   UI   http://localhost:5173  (Vite dev server, forwards API calls to :8000)
#
# Press Ctrl+C to stop both.

set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

PY="$ROOT/.venv/bin/python"

# ── Checks ────────────────────────────────────────────────────────────────────
if [[ ! -x "$PY" ]]; then
  echo "No virtualenv at .venv. Create it first:"
  echo "  python3 -m venv .venv && .venv/bin/pip install -e '.[api]'"
  exit 1
fi
if [[ ! -f .env ]]; then
  echo "Warning: no .env file — copy .env.example to .env and fill in your keys."
fi
if [[ ! -d ui/node_modules ]]; then
  echo "Installing UI dependencies..."
  (cd ui && npm install)
fi
for port in 8000 5173; do
  if lsof -iTCP:"$port" -sTCP:LISTEN >/dev/null 2>&1; then
    echo "Port $port is already in use. Stop whatever is running there first:"
    echo "  lsof -iTCP:$port -sTCP:LISTEN"
    exit 1
  fi
done

# ── Start both; stop both on Ctrl+C or if either exits ────────────────────────
cleanup() {
  trap - INT TERM EXIT
  echo
  echo "Stopping servers..."
  kill "$API_PID" "$UI_PID" 2>/dev/null || true
  wait 2>/dev/null || true
}
trap cleanup INT TERM EXIT

"$PY" -m uvicorn api.main:app --host 127.0.0.1 --port 8000 --reload &
API_PID=$!

(cd ui && exec npm run dev) &
UI_PID=$!

echo
echo "  API  http://127.0.0.1:8000"
echo "  UI   http://localhost:5173   ← open this"
echo "  Ctrl+C to stop"
echo

# Exit as soon as either server stops (e.g. a crash), taking the other down too.
# (A polling loop, because macOS's bash 3.2 has no `wait -n`.)
while kill -0 "$API_PID" 2>/dev/null && kill -0 "$UI_PID" 2>/dev/null; do
  sleep 1
done
echo "A server exited — shutting down the other."
