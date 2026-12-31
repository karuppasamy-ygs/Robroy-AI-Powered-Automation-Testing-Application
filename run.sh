#!/usr/bin/env bash
# Start the QA platform (API + dashboard) on http://<server>:8000
set -euo pipefail
cd "$(dirname "$0")"
[ -d frontend/dist ] || (cd frontend && npm install && npm run build)
exec .venv/bin/uvicorn backend.app.main:app --host "${HOST:-0.0.0.0}" --port "${PORT:-8000}"
