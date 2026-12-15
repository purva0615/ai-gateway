#!/usr/bin/env sh
set -eu
cd "$(dirname "$0")"
if [ -f .env ]; then
  # .env is read by Python, not evaluated as shell code.
  exec python scripts/start.py
fi
python -m alembic upgrade head
exec python -m uvicorn gateway.main:app --host 127.0.0.1 --port 8000
