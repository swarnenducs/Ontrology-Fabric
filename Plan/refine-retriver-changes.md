# Retrieval and session changes

Branch `feature/refine-retriver` starts from `feature/dummy-api` at `06062aa`.

## Ontology upload and retrieval

The combined web app defaults to `RETRIEVAL_MODE=full`. Upload a UTF-8 .yml, .yaml or .md file up to 1 MiB. Markdown requires one fenced YAML block. SQL retains the original revision for download. The server validates the upload, writes the cleaned YAML to one Chroma record and verifies its contents before switching. An invalid upload leaves the active record unchanged.

Each question retrieves the entire document by ID. Grounding, SQL generation and correction use that document and the runtime SQL permissions. Full mode requires no embedding service. The uploaded ontology goes to the chat provider, so use an approved deployment with sufficient context capacity. The supplied v19 produced about 160,000 characters of context.

**V19 compatibility** — The file reports version 1.6 internally. Full mode preserves its extended definitions for the model. SQL execution still uses the last validated physical catalog. References to new views and columns can fail validation. Re-upload v19 if an earlier release indexed only its business definitions.

Standalone MCP defaults to hybrid retrieval. For the combined Azure app, select `RETRIEVAL_MODE=hybrid` and configure the embedding deployment to use vector search, keyword ranking and intent matching. See [Azure setup](../deploy/azure/README.md).

## Authentication and history

In single-user mode, send the original username and configured secret to `POST /api/v1/admin/token`. Use the returned bearer token on subsequent requests. The JWT and /me contain the case-sensitive SHA-256 username digest. Sign in again after upgrading. Existing session ownership migrates on login. Legacy usernames containing exactly 64 hexadecimal characters require manual review. Anyone with the shared key can choose any username and has admin access.

## Answer confidence

Fresh SQL answers expose `confidence_score`, `confidence_level`, `confidence_breakdown` and `confidence_notes`. Details shows the executed SQL and points for data sources (30), intent (20), SQL validation (20), rule references (15) and result review (15). High starts at 90 and moderate at 70. These points summarize the recorded checks. They do not establish the probability of a correct answer.

## Local verification

1. Set the chat model and provider key in api/.env. Keep credentials outside Git.
2. Run `.venv/bin/python scripts/package_webapp.py` after source edits, then `.venv/bin/python scripts/check_webapp_zip.py`.
3. Run `.venv/bin/python scripts/run_webapp_local.py` and open http://localhost:8080. Local execution uses the SQLite mirror.
4. Upload v19, confirm one active record, and check revision history after restart. Ask a supported pricing question and inspect the SQL and confidence breakdown in Details.

Offline checks covered retrieval after restart, rejected uploads, session isolation, confidence scoring, web rendering and ZIP startup. Live Fabric execution and answer accuracy against standard_test remain unverified.
