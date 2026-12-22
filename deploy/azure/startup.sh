#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
export PYTHONPATH="$PWD/api:$PWD/mcp_server:${PYTHONPATH:-}"
export PYTHONUNBUFFERED=1
export ANONYMIZED_TELEMETRY=False
export APP_ENV=azure
export RESULTS_DIR=/home/data/fabric-assistant/results
export TIKTOKEN_CACHE_DIR=/home/data/fabric-assistant/tokenizer
mkdir -p "$RESULTS_DIR" "$TIKTOKEN_CACHE_DIR"
exec python -m uvicorn combined:create_app --factory --host 0.0.0.0 --port "${PORT:-8000}" --workers 1 --no-access-log
