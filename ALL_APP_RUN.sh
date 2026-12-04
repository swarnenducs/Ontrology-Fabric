#!/usr/bin/env bash
# Ensure shared .venv (create + install from requirements.lock if needed), activate, run all apps.
#
# Usage:
#   chmod +x ALL_APP_RUN.sh
#   ./ALL_APP_RUN.sh
#   ./ALL_APP_RUN.sh --stop
#   ./ALL_APP_RUN.sh --reinstall
#   ./ALL_APP_RUN.sh --no-migrate
#   ./ALL_APP_RUN.sh --skip-install
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
LOG_DIR="${ROOT}/data/run_logs"
VENV_DIR="${ROOT}/.venv"
VENV_PY="${VENV_DIR}/bin/python"
VENV_ACTIVATE="${VENV_DIR}/bin/activate"
LOCK_FILE="${ROOT}/requirements.lock"
MARKER="${VENV_DIR}/.ontrology_deps_ok"
mkdir -p "${LOG_DIR}"

NO_MIGRATE=0
DO_STOP=0
REINSTALL=0
SKIP_INSTALL=0
PYTHON_OVERRIDE="${PYTHON:-}"

usage() {
  echo "Usage: $0 [--no-migrate] [--stop] [--reinstall] [--skip-install] [--python /path/to/python]"
  exit 2
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --no-migrate) NO_MIGRATE=1; shift ;;
    --stop) DO_STOP=1; shift ;;
    --reinstall) REINSTALL=1; shift ;;
    --skip-install) SKIP_INSTALL=1; shift ;;
    --python) PYTHON_OVERRIDE="${2:-}"; shift 2 ;;
    -h|--help) usage ;;
    *) echo "Unknown arg: $1"; usage ;;
  esac
done

port_open() {
  local port="$1"
  if command -v nc >/dev/null 2>&1; then
    nc -z 127.0.0.1 "$port" >/dev/null 2>&1
    return $?
  fi
  (echo >/dev/tcp/127.0.0.1/"$port") >/dev/null 2>&1
}

wait_port() {
  local port="$1" timeout="${2:-90}" i=0
  while (( i < timeout * 2 )); do
    if port_open "$port"; then
      return 0
    fi
    sleep 0.5
    i=$((i + 1))
  done
  echo "Timed out waiting for port ${port}" >&2
  return 1
}

stop_apps() {
  for name in mcp api ui; do
    local pidfile="${LOG_DIR}/${name}.pid"
    if [[ -f "$pidfile" ]]; then
      local pid
      pid="$(cat "$pidfile" || true)"
      if [[ -n "${pid}" ]] && kill -0 "$pid" 2>/dev/null; then
        echo "Stopping ${name} (PID ${pid})"
        kill "$pid" 2>/dev/null || true
        sleep 1
        kill -9 "$pid" 2>/dev/null || true
      fi
      rm -f "$pidfile"
    fi
  done
  if command -v lsof >/dev/null 2>&1; then
    for port in 8001 8000 7860; do
      lsof -tiTCP:"$port" -sTCP:LISTEN 2>/dev/null | xargs -r kill -9 2>/dev/null || true
    done
  fi
  echo "Stopped MCP / API / UI (if they were running)."
}

find_bootstrap_python() {
  if [[ -n "${PYTHON_OVERRIDE}" ]]; then
    if [[ ! -x "${PYTHON_OVERRIDE}" ]]; then
      echo "Python not found: ${PYTHON_OVERRIDE}" >&2
      exit 1
    fi
    echo "${PYTHON_OVERRIDE}"
    return
  fi
  for c in python3.12 python3 python; do
    if command -v "$c" >/dev/null 2>&1; then
      command -v "$c"
      return
    fi
  done
  echo "No system Python found. Install Python 3.12+ then re-run." >&2
  exit 1
}

venv_healthy() {
  local py="$1"
  [[ -x "$py" ]] || return 1
  "$py" -c "import fastapi, gradio, fastmcp, alembic" >/dev/null 2>&1
}

ensure_venv() {
  local bootstrap="$1"
  local created=0

  if [[ ! -x "${VENV_PY}" ]]; then
    echo "Creating shared virtualenv at ${VENV_DIR} …"
    "$bootstrap" -m venv "${VENV_DIR}"
    created=1
  else
    echo "Using existing virtualenv: ${VENV_DIR}"
  fi

  # shellcheck disable=SC1090
  source "${VENV_ACTIVATE}"

  if [[ "${SKIP_INSTALL}" -eq 1 ]]; then
    echo "Skipping dependency install (--skip-install)."
    return
  fi

  if [[ "${REINSTALL}" -eq 0 && "${created}" -eq 0 && -f "${MARKER}" ]] && venv_healthy "${VENV_PY}"; then
    echo "Dependencies look OK (fastapi/gradio/fastmcp/alembic importable)."
    return
  fi

  if [[ ! -f "${LOCK_FILE}" ]]; then
    echo "Missing requirements.lock at repo root." >&2
    exit 1
  fi

  echo "Installing dependencies from requirements.lock (this can take a few minutes)…"
  python -m pip install --upgrade pip
  python -m pip install -r "${LOCK_FILE}"
  if ! venv_healthy "${VENV_PY}"; then
    echo "Install finished but required packages still do not import." >&2
    exit 1
  fi
  date -Iseconds >"${MARKER}" 2>/dev/null || date >"${MARKER}"
  echo "Virtualenv ready."
}

ensure_dotenvs() {
  local proj
  for proj in mcp_server api ui; do
    if [[ ! -f "${ROOT}/${proj}/.env" ]]; then
      if [[ -f "${ROOT}/${proj}/.env.example" ]]; then
        cp "${ROOT}/${proj}/.env.example" "${ROOT}/${proj}/.env"
        echo "Created ${proj}/.env from .env.example — fill in secrets before use."
      else
        echo "Missing ${proj}/.env and no .env.example to copy." >&2
        exit 1
      fi
    fi
  done
}

if [[ "$DO_STOP" -eq 1 ]]; then
  stop_apps
  exit 0
fi

echo "Root: ${ROOT}"
BOOTSTRAP="$(find_bootstrap_python)"
echo "Bootstrap Python: ${BOOTSTRAP}"
ensure_venv "${BOOTSTRAP}"
ensure_dotenvs

cleanup() {
  echo ""
  echo "Shutting down…"
  stop_apps
}
trap cleanup INT TERM

if [[ "$NO_MIGRATE" -eq 0 ]]; then
  echo "Migrating API context store (alembic upgrade head)…"
  (cd "${ROOT}/api" && python -m alembic upgrade head)
fi

echo "Starting MCP on :8001…"
(
  # shellcheck disable=SC1090
  source "${VENV_ACTIVATE}"
  cd "${ROOT}/mcp_server"
  python -m fabric_mcp.server >>"${LOG_DIR}/mcp.log" 2>&1 &
  echo $! >"${LOG_DIR}/mcp.pid"
)
wait_port 8001 90
echo "MCP is up."

echo "Starting API on :8000…"
(
  # shellcheck disable=SC1090
  source "${VENV_ACTIVATE}"
  cd "${ROOT}/api"
  python -m nl2sql_api.rest --host 127.0.0.1 --port 8000 >>"${LOG_DIR}/api.log" 2>&1 &
  echo $! >"${LOG_DIR}/api.pid"
)
wait_port 8000 90
echo "API is up."

echo "Starting UI on :7860…"
(
  # shellcheck disable=SC1090
  source "${VENV_ACTIVATE}"
  cd "${ROOT}/ui"
  python -m nl2sql_ui >>"${LOG_DIR}/ui.log" 2>&1 &
  echo $! >"${LOG_DIR}/ui.pid"
)
wait_port 7860 90

echo ""
echo "All apps running (venv: ${VENV_DIR}):"
echo "  MCP  http://127.0.0.1:8001/mcp"
echo "  API  http://127.0.0.1:8000/docs   (health: /health)"
echo "  UI   http://127.0.0.1:7860"
echo "Logs:  ${LOG_DIR}"
echo "Stop:  Ctrl+C  or  ./ALL_APP_RUN.sh --stop"
echo ""
echo "Foreground keeper — Ctrl+C stops all three."
tail -n 0 -F "${LOG_DIR}/mcp.log" "${LOG_DIR}/api.log" "${LOG_DIR}/ui.log" &
TAIL_PID=$!
wait "$(cat "${LOG_DIR}/api.pid")" || true
kill "$TAIL_PID" 2>/dev/null || true
cleanup
