#!/usr/bin/env bash
# Container / App Service entry helpers (Phase 14).
# Prefer the per-service Docker CMD. Use this when a single start command must migrate then serve.
set -euo pipefail

ROLE="${1:-api}"

case "$ROLE" in
  api)
    cd /app/api
    echo "Running alembic upgrade head…"
    alembic upgrade head
    exec python -m nl2sql_api.rest --host 0.0.0.0 --port "${PORT:-8000}"
    ;;
  mcp)
    cd /app/mcp_server
    exec python -m fabric_mcp.server --host 0.0.0.0 --port "${PORT:-8001}"
    ;;
  ui)
    cd /app/ui
    exec python -m nl2sql_ui --host 0.0.0.0 --port "${PORT:-7860}"
    ;;
  *)
    echo "usage: startup.sh [api|mcp|ui]" >&2
    exit 2
    ;;
esac
