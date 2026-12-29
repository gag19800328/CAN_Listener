#!/usr/bin/env sh
# CAN Listener launcher for Linux / macOS (first run creates .venv and installs requirements)
ROOT="$(cd "$(dirname "$0")" && pwd)"
cd "$ROOT" || exit 1
if [ ! -f "$ROOT/can_listener/__main__.py" ]; then
  echo "[ERROR] $ROOT/can_listener/__main__.py not found; copy the whole project folder." >&2
  exit 1
fi
[ -x .venv/bin/python ] || python3 -m venv .venv || exit 1
.venv/bin/python -c "import can, serial, aiohttp" 2>/dev/null || .venv/bin/pip install -r requirements.txt || exit 1
PYTHONPATH="$ROOT${PYTHONPATH:+:$PYTHONPATH}" exec .venv/bin/python -m can_listener "$@"
