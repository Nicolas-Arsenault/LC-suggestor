#!/usr/bin/env bash
# One command to run LC Coach: creates the venv on first run, installs deps, sets up
# missing data files (app/bootstrap.py), starts the server.
# Usage: ./run.sh [port]   (default 8000) → open http://127.0.0.1:<port>
set -euo pipefail
cd "$(dirname "$0")"
if [ ! -d .venv ]; then
  python3 -m venv .venv
fi
.venv/bin/pip install -q -r requirements.txt
# First run: create missing data files (empty log, band, ratings download). Never overwrites.
.venv/bin/python -m app.bootstrap "${LC_DATA_DIR:-data}"
echo "LC Coach → http://127.0.0.1:${1:-8000}"
exec .venv/bin/uvicorn app.main:create_app --factory --host 127.0.0.1 --port "${1:-8000}"
