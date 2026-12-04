# Final report — Ontrology-Fabric (Definition of Done)

Plan phases **0–14 are complete** for local delivery. There is no Phase 15 in `Plan/execution_prompt.md`. Remaining work is environmental (Docker build, live Azure, workbook overlays), not a new coded phase.

## Run the app (local)

From the repo root (each project needs its `.env` from `.env.example`):

| OS | Command |
|---|---|
| Windows | `.\ALL_APP_RUN.cmd` (creates/activates `.venv` from `requirements.lock` if needed) |
| Linux / macOS | `chmod +x ALL_APP_RUN.sh && ./ALL_APP_RUN.sh` |

Both runners: reuse `.venv` when healthy; otherwise `python -m venv .venv` + `pip install -r requirements.lock`. Optional: `--reinstall` / `-Reinstall`, `--skip-install` / `-SkipInstall`. Missing project `.env` files are copied from `.env.example`.

| Process | URL |
|---|---|
| MCP | http://127.0.0.1:8001/mcp |
| API | http://127.0.0.1:8000/docs · `/health` · `/ready` |
| UI | http://127.0.0.1:7860 |

Stop: `.\ALL_APP_RUN.ps1 -Stop` / `./ALL_APP_RUN.sh --stop` (or Ctrl+C on Linux keeper).

Manual three-terminal equivalent:

```text
mcp_server/  →  python -m fabric_mcp.server
api/         →  alembic upgrade head && python -m nl2sql_api.rest
ui/          →  python -m nl2sql_ui
```

Use the repo `.venv` Python (`\.venv\Scripts\python` or `.venv/bin/python`).

## Test suites

| Project | Command |
|---|---|
| MCP | `cd mcp_server && python -m pytest -m gate_pr` |
| API | `cd api && python -m pytest -m gate_pr` |
| UI | `cd ui && python -m pytest -m gate_pr` |
| System | `cd system_tests && python -m pytest -m gate_pr` |
| Eval | `python -m eval` (needs MCP up + chat key in `api/.env`) |
| Azure A tests (collect) | `cd api && python -m pytest -m env_azure --collect-only` |

## What is verified vs only packaged

| Verified locally | Packaged / unimplemented here |
|---|---|
| Phases 0–13 behaviour, §5.6 typed payloads, Gradio renderers | Docker image build (no Docker on build host) |
| gate_pr green (API/UI; MCP drift script) | Live Fabric, Azure SQL, Entra, Azure OpenAI |
| Fabric drift vs SQLite mirror | Workbook overlays (views/procedures) |
| `env_azure` tests exist (10 collected) | Pre-prod REL run on Azure |

## Open ontology waivers

See `ontology/waivers.yml` (documented integrity waivers; workbook still absent → empty view/procedure overlays).

## Key docs

- Progress: `docs/PROGRESS.md`
- Decisions: `docs/IMPLEMENTATION_NOTES.md`
- React answer contract: `docs/typed_answer_payload_contract.md`
- Azure runbook: `docs/DEPLOY_AZURE.md`
- Release gate: `docs/RELEASE_CHECKLIST.md`
