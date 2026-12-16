#!/usr/bin/env sh
# Starts the bot through run.py, which restarts it after /update, /restart or a crash.
# Usage: ./start.sh   (stop with Ctrl+C)
cd "$(dirname "$0")" || exit 1
PY=python3
if [ -x .venv/bin/python ]; then PY=.venv/bin/python
elif [ -x venv/bin/python ]; then PY=venv/bin/python
elif ! command -v python3 >/dev/null 2>&1; then PY=python
fi
exec "$PY" run.py "$@"
