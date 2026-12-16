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
