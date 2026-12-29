#!/usr/bin/env sh
# CAN Listener - Linux / macOS 啟動腳本 (第一次執行會自動安裝相依套件)
cd "$(dirname "$0")"
if [ ! -d .venv ]; then
  python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
fi
exec .venv/bin/python -m can_listener "$@"
