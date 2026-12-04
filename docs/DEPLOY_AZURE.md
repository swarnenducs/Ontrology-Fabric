# Deploy to Azure (Phase 14)

Three processes, three images (see root `Dockerfile` targets `mcp`, `api`, `ui`). No live Azure was exercised in Phase 14; this document is the runbook for a pre-prod slot.

## Images

```bash
docker build --target mcp -t <acr>.azurecr.io/ontrology-mcp:<tag> .
docker build --target api -t <acr>.azurecr.io/ontrology-api:<tag> .
docker build --target ui  -t <acr>.azurecr.io/ontrology-ui:<tag> .
```

Each image includes **ODBC Driver 18** (needed for Fabric + Azure SQL). Health probes:

| Service | Probe |
|---|---|
| MCP | TCP `:8001` (streamable HTTP; no public `/health`) |
| API | `GET /health` (liveness), `GET /ready` (readiness — schema + MCP) |
| UI | `GET /` on `:7860` |

API start with migration: set the container command to `/app/scripts/startup.sh api` (runs `alembic upgrade head`, then uvicorn).

## Hosting

Prefer **Azure Container Apps** (or App Service for Containers) with:

1. **Easy Auth (Entra ID)** on the UI ingress — `UI_REQUIRE_AUTH=true`, `APP_ENV=azure`.
2. Private networking between UI → API → MCP (MCP not publicly exposed).
3. Two **managed identities** (or one with two roles):
   - **Gold read** — Fabric warehouse / lakehouse (MCP).
   - **Context read/write** — Azure SQL context database (API).

## Configuration

Copy from each project's `.env.example`. In azure:

| Area | Notes |
|---|---|
| Secrets | Key Vault references for `LLM_API_KEY` / client secrets; prefer Entra for Azure OpenAI and SQL |
| `MCP_SERVER_URL` | `https://<mcp-internal>/mcp` (HTTPS required when `APP_ENV=azure`) |
| `MCP_AUTH_*` / `MCP_ALLOWED_CLIENT_IDS` | API's identity must be an allowed MCP client |
| `CONTEXT_SQL_*` | Azure SQL; `CONTEXT_SQL_AUTH=managed_identity` |
| `FABRIC_*` | MCP only; read-only. Prefer `FABRIC_AUTH=managed_identity` (or `default` with `FABRIC_PREFER_CLI_CREDENTIAL=false`). Local laptop: `FABRIC_AUTH=cli` after `az login`. |
| `ADMIN_API_KEY_HASHES` | Required in azure (hashed keys only) |
| `CORS_ALLOWED_ORIGINS` | Exact UI origin(s); never `*` |
| `JWT_DEV_SECRET` | Must be unset in azure |

## Data & jobs

1. **Alembic** — run before traffic (`startup.sh api` or a one-shot Job).
2. **Retention** — schedule `POST /admin/retention/purge` with an admin key (Container Apps job / Logic App).
3. **Ontology drift** — schedule `python /app/scripts/check_fabric_drift.py` in the MCP image against Fabric; never auto-merge findings into YAML.
4. **Exports** — local disk is fine for a single replica; for multi-replica move `EXPORTS_DIR` / `RESULTS_DIR` to Blob + SAS (later).

## Auth flow (UI)

Easy Auth validates the user. The UI forwards an access token for `API_AUDIENCE` as `Authorization: Bearer …` (see `ui/nl2sql_ui/identity.py`). Unauthenticated requests must not reach the Gradio app when `UI_REQUIRE_AUTH=true`.

## Smoke after deploy

1. `GET https://<api>/health` → 200; `GET /ready` → 200.
2. Sign in to UI → ask a golden question → Results + SQL + grounding tabs populate.
3. Second user cannot open the first user's session (404).
4. `pytest -m env_azure` against the pre-prod slot (CM-05 MSSQL, CM-07, gate_rel azure auth suite).
