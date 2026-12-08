#!/usr/bin/env bash
# One command to run LC Coach: creates the venv on first run, installs deps, starts the server.
# Usage: ./run.sh [port]   (default 8000) → open http://127.0.0.1:<port>
set -euo pipefail
cd "$(dirname "$0")"
if [ ! -d .venv ]; then
  python3 -m venv .venv
fi
.venv/bin/pip install -q -r requirements.txt
if [ ! -f data/lc-log.json ]; then
  echo "data/lc-log.json not found — copy data/lc-log.example.json to start fresh." >&2
  exit 1
fi
exec .venv/bin/uvicorn app.main:create_app --factory --host 127.0.0.1 --port "${1:-8000}"
