#!/usr/bin/env bash
# Start the dummy Gold Layer API for the web UI. No repo venv, database, or API key.
#
#   ./run.sh
#   ./run.sh --port 8090
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PORT=8090
while [[ $# -gt 0 ]]; do
  case "$1" in
    --port) PORT="${2:?}"; shift 2 ;;
    -h|--help) echo "Usage: $0 [--port 8090]"; exit 0 ;;
    *) echo "Unknown arg: $1"; exit 2 ;;
  esac
done

cd "${ROOT}"
if [[ ! -x .venv/bin/python ]]; then
  echo "Creating ${ROOT}/.venv …"
  python3 -m venv .venv
fi
if ! .venv/bin/python -c "import fastapi, uvicorn" >/dev/null 2>&1; then
  echo "Installing dummy API dependencies …"
  .venv/bin/python -m pip install --upgrade pip
  .venv/bin/python -m pip install -r requirements.txt
fi

echo ""
echo "Dummy API  http://127.0.0.1:${PORT}"
echo "Scenarios  http://127.0.0.1:${PORT}/dummy/scenarios"
echo "Docs       http://127.0.0.1:${PORT}/docs"
echo "Point the web app at that base URL. Token: POST /auth/dev-token {\"user_id\":\"ui-dev\"}"
echo ""
exec .venv/bin/python -m uvicorn app:app --host 127.0.0.1 --port "${PORT}" --reload
