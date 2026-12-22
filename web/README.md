# Gold Layer Assistant: React client

A browser chat client for the NL-to-SQL REST API. It is a separate project: it shares no code with
`mcp_server/`, `api/` or `ui/` (the Gradio app) and talks to the API only over HTTP, using the typed answer
payload in `docs/typed_answer_payload_contract.md`.

## Run it

You need Node.js 20 or later, and the API running on port 8000 (`cd api && python -m nl2sql_api.rest`, with the
MCP server running too).

```
cd web
npm install
npm run dev          # http://127.0.0.1:5173
```

The dev server forwards `/v1`, `/auth`, `/health` and `/ready` to the API, so the browser sees one origin and
the API needs no CORS setting. To use another API, set `NL2SQL_API_URL` (see `.env.example`).

Sign-in: against a **local** API the app asks `POST /auth/dev-token` for a token for `VITE_DEV_USER`
(default `local-dev`). Against **Azure**, serve the built app behind the same App Service sign-in (Easy Auth)
as the API; the dev-token call then fails quietly and the platform signs the requests.

## Other commands

```
npm test             # Vitest: SSE parser, formatting, block rendering, full chat flow against a fake fetch
npm run typecheck
npm run build        # static files in dist/ (serve them from the same origin as the API, or set CORS_ALLOWED_ORIGINS)
```

## What it shows

- Sidebar: new chat, search, recent conversations (with summary status).
- Chat: business explanation first, then the data. Tables show up to 10 rows with numbers right-aligned;
  when there are more, the answer offers every row in Excel and a "Yes, all N rows in Excel" button replies
  for you. Clarification questions come with option buttons.
- Blocks: text, scalar, record, list, table (CSV / Excel download), notice, file (download), email draft
  (Copy email, Open in mail app). Unknown block types are shown as raw JSON so nothing is lost.
- Each answer: Copy, Helpful / Not helpful, Details (data sources, rules, SQL and calls, for the data team).
- Top bar: environment, data as-of date, conversation memory meter, Export PPT / PDF, End session.

## Replace the ontology

Use the real REST API and MCP server. The standalone dummy API does not write to Chroma.

1. Set the same random `MCP_UPLOAD_SECRET` (at least 32 characters) in the API and MCP server environments. Generate it with `openssl rand -hex 32`. Keep it server-side.
2. Generate a separate admin key. Configure its SHA-256 digest in the API's `ADMIN_API_KEY_HASHES` as `ops:<hex digest>`. To compute the digest use `printf %s "$ADMIN_KEY" | shasum -a 256`. Preserve any existing entries. Keep the original key for the dialog.
3. Configure MCP's embedding credentials for the provider and model used by the seed index. The provider receives ontology text and may charge for embeddings. Run one MCP server with a writable persistent volume beside `CHROMA_PATH`. Restart MCP and the API after configuration changes.
4. Run the web app against port 8000. Select **Upload ontology** in the top bar. Local development requests a separate Admin token for the upload. In Azure the signed-in identity needs the Admin role. Both require the admin key.
5. Select a UTF-8 Markdown file up to 1 MiB containing exactly one fenced `yaml` block with the complete ontology. Use the example under `mcp_server/ontology/` as a template. Enter the admin key and select **Replace embeddings**. Start a new conversation to avoid carrying over previous chat context.

The browser sends JSON with `filename` and `markdown` to `POST /admin/ontology/upload`. The server validates against the existing overlays, integrity rules and waivers. It builds a new collection, verifies its fingerprint and count, switches the active ontology, then deletes the previous live collection. A failed validation or build leaves the previous version active. If a request times out, check `GET /admin/ontology/integrity` before retrying. A cleanup warning means the new version is active and MCP will retry deletion at restart.

The live YAML and Chroma database persist in a sibling directory named after the seed directory with the suffix `_live` (default `mcp_server/data/chroma_ontology_db_live/`). The repository seed stays unchanged. After an upload, the live version takes precedence on restart. The command-line seed indexing script updates only the seed. Multi-replica synchronization is unsupported.

### SQL revision history

Run `alembic upgrade head` in `api/` before starting the API. Migration 0005 adds `ontology_versions` to the SQL context store. The first history check or upload imports the existing MCP YAML as a fenced Markdown baseline. Earlier Markdown prose is unavailable for this baseline. Each subsequent accepted upload keeps its full Markdown under a separate SQL revision number, even if the declared version stays the same.

Open **Upload ontology**, enter the admin key and choose **View revision history**. To reinstate an older revision, download its Markdown and upload it again. This preserves history and creates a new revision. Admin endpoints are `GET /admin/ontology/versions` and `GET /admin/ontology/versions/{number}`.

The API archives the source before requesting reindexing. Invalid or busy submissions are removed. An unconfirmed call can leave a pending row. History checks reconcile the live MCP revision with SQL. Back up both the SQL store and the MCP live directory. Only the active revision has a live vector collection.

The upload dialog requests `Accept: text/event-stream` on the same upload endpoint. It shows SQL staging, ontology validation, embedding generation, Chroma indexing, verification, activation, cleanup and SQL confirmation. Each progress event marks a stage starting. Only a terminal `complete` confirms success. A disconnected stream leaves the outcome unconfirmed. Check revision history before retrying. Clients requesting JSON retain the original response format.
