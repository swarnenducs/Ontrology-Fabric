# Typed Answer Payload Contract (API → UI)

**Audience:** React (or any) UI team implementing the Gold Layer NL-to-SQL chat client  
**Status:** Implemented in API + Gradio (2026-12-04). UIs must not invent shapes from raw values.  
**Related:** `Plan/improvement plan.md` §5.6 · SSE models in `api/nl2sql_api/rest/schemas.py` · builder `api/nl2sql_api/graph/answer_payload.py`

---

## 1. Ownership

| Layer | Responsibility |
|---|---|
| **API** | Decide response shape. Emit ordered typed `blocks[]`. Format every display string (`d`). Attach column/value metadata (`value_type`, `semantic_type`, units). Persist the same payload for Resume. |
| **UI** | Render blocks top-to-bottom via a registry. Never reformat numbers. Never guess “is this a table?” from cell values. Unknown `type` → collapsed JSON fallback; do not break the turn. |

The UI is a **typed-block renderer**, not a data interpreter.

---

## 2. Envelope

Every terminal chat outcome (live SSE and stored history) carries one payload:

```json
{
  "payload_version": "1.0",
  "status": "answer",
  "request_id": "req_01HXYZ",
  "as_of": "2026-10-18",
  "blocks": [ /* ordered */ ],
  "grounding_trace": { /* see §7 */ },
  "files": []
}
```

| Field | Type | Notes |
|---|---|---|
| `payload_version` | `"1.0"` | Bump only on breaking schema changes. Ignore unknown fields; fail soft on unknown block types. |
| `status` | enum | `answer` \| `clarification` \| `not_documented` \| `error` \| `unavailable` |
| `request_id` | string | Stable id for Results paging, downloads, feedback. |
| `as_of` | string \| null | Business as-of date when known (ISO date). |
| `blocks` | `Block[]` | Ordered; render all of them. |
| `grounding_trace` | object \| null | Present on data answers; omit/null for pure notices. |
| `files` | `FileRef[]` | Optional export metadata (also may appear as `file` blocks). |

### 2.1 Value cells: always `{ v, d }`

Every scalar cell / metric value is a **ValueCell**:

```ts
type ValueCell = {
  v: string | number | boolean | null; // raw; decimals arrive as strings
  d: string;                           // server-formatted display; UI shows this
};
```

- Show **`d`** in the UI.
- Use **`v`** for copy, clipboard, downloads, and chart series — never re-apply locale formatting.
- `null` / missing → display **"—"** (em dash). Do not show `"null"`.

---

## 3. Where the payload appears

### 3.1 Live turn (SSE)

`POST /v1/sessions/{session_id}/messages`  
`POST /v1/sessions/{session_id}/resume`

Stream order:

1. Zero or more `event: progress` — `{ "step", "label" }` (show as step chips / accordion).
2. Exactly one terminal event carrying the envelope (or mapped into it — see migration note §10):
   - `answer` · `clarification` · `not_documented` · `error`
3. `event: done` — `{ "request_id", "status", "context_tokens?" }`

Clients should keep rendering progress until `done`, then freeze the turn.

### 3.2 History / Resume

`GET /v1/sessions/{session_id}/messages`

Each assistant turn includes the **same stored envelope** (or a field that embeds it). Re-render with the same registry so Resume matches the original turn.

### 3.3 Large results (paging & download)

When a `table` block is truncated for chat:

| Purpose | Method |
|---|---|
| Page rows | `GET /v1/sessions/{id}/results/{request_id}?page=&page_size=` |
| Download | `GET /v1/sessions/{id}/results/{request_id}/download?format=csv\|xlsx` |

Chat preview holds at most `UI_MAX_TABLE_ROWS` (server-enforced; typically ≤ 500, chat Markdown preview often ≤ 20×8). Always prefer `total_rows` + `next_page_url` from the block over guessing.

> **Today:** `GET .../results/{request_id}?limit=` returns flat `{ columns, rows, row_count, ... }`. The typed-column metadata will be added with this contract; until then treat Results as a fallback tabular view.

### 3.4 Auth

All routes require `Authorization: Bearer <JWT>`. Local: `POST /auth/dev-token`. Azure: Entra / Easy Auth token for the API audience.

---

## 4. Block types

```ts
type Block =
  | TextBlock
  | ScalarBlock
  | RecordBlock
  | ListBlock
  | TableBlock
  | ChartBlock      // optional
  | FileBlock
  | NoticeBlock
  | ClarificationBlock
  | EmailBlock;     // draft email over an earlier answer
```

Every block has at least:

```ts
type BlockBase = {
  type: string;
  id?: string; // optional stable id within the turn
};
```

### 4.1 `text`

Business prose / explanation.

```json
{ "type": "text", "markdown": "Revenue over the 12 months to **2026-10-18** was …" }
```

| Field | Type | UI |
|---|---|---|
| `markdown` | string | Render as Markdown after escaping untrusted segments if your MD pipeline doesn’t already sanitize. Prefer a safe MD renderer (no raw HTML). |

**Chat:** yes · **Details:** —

### 4.2 `scalar`

One metric (1×1 result).

```json
{
  "type": "scalar",
  "label": "Current agreements",
  "value": { "v": "1284", "d": "1,284" },
  "value_type": "integer",
  "semantic_type": "count",
  "unit": null,
  "currency": null,
  "as_of": "2026-10-18"
}
```

**Chat:** metric card (large `d`, label, unit/currency if present, as-of)  
**Details → Results:** one-row table

### 4.3 `record`

One row, several fields.

```json
{
  "type": "record",
  "title": "Agreement A100234",
  "fields": [
    {
      "key": "rebate_pct",
      "label": "Rebate %",
      "value": { "v": "0.153", "d": "15.3%" },
      "value_type": "decimal",
      "semantic_type": "percent",
      "precision": 18,
      "scale": "percent"
    },
    {
      "key": "admin_fee_pct",
      "label": "Admin fee %",
      "value": { "v": "0.025", "d": "2.5%" },
      "value_type": "decimal",
      "semantic_type": "percent",
      "scale": "percent"
    }
  ]
}
```

**Chat:** two-column label / value table  
**Details → Results:** same

### 4.4 `list`

Many rows × one column.

```json
{
  "type": "list",
  "label": "Products",
  "items": [
    { "v": "PROD-001", "d": "PROD-001" },
    { "v": "PROD-002", "d": "PROD-002" }
  ],
  "total_items": 2,
  "truncated": false
}
```

**Chat:** bulleted list, cap display at ~50 items then “+N more — see Results”  
**Details → Results:** one-column table

### 4.5 `table`

Many rows × many columns (also each result set of a procedure → separate `table` blocks).

```json
{
  "type": "table",
  "title": "Revenue by agreement",
  "columns": [
    {
      "key": "AGREEMENT_NUM",
      "label": "Agreement #",
      "value_type": "string",
      "semantic_type": "identifier"
    },
    {
      "key": "revenue",
      "label": "Revenue",
      "value_type": "decimal",
      "semantic_type": "currency",
      "currency": "USD",
      "precision": 18,
      "scale": 6
    }
  ],
  "rows": [
    [
      { "v": "0000012345", "d": "0000012345" },
      { "v": "184233.410000", "d": "184,233.41" }
    ]
  ],
  "row_count_shown": 1,
  "total_rows": 214,
  "truncated": true,
  "next_page_url": "/v1/sessions/sess_1/results/req_01HXYZ?page=2&page_size=50",
  "download_urls": {
    "csv": "/v1/sessions/sess_1/results/req_01HXYZ/download?format=csv",
    "xlsx": "/v1/sessions/sess_1/results/req_01HXYZ/download?format=xlsx"
  }
}
```

**Chat:** always inline, directly under the business explanation (`text` block) that comes first:
- `rows` holds at most the first **10** rows (and 12 columns); render them as a compact table using `d`,
  numbers right-aligned, with a footer such as `Showing 10 of 214 rows`.
- When `total_rows` > 10 the API follows the table with a `MORE_ROWS` notice (§4.8) that offers every row
  in Excel. A client may show a one-click "Yes, all 214 rows in Excel" button that sends the message `yes`.

**Details → Results:** full grid with column types, right-aligned numbers, paging, CSV/XLSX

### 4.6 `chart` (optional)

Only simple shapes; API decides eligibility.

```json
{
  "type": "chart",
  "chart_type": "line",
  "title": "Monthly revenue",
  "x_key": "month",
  "y_keys": ["revenue"],
  "source_table_block_id": "blk_table_1"
}
```

| `chart_type` | When API may send it |
|---|---|
| `line` | date/time + number |
| `bar` | category + number, ≤ ~30 rows |

**Chat:** plot if the shell supports it; otherwise Details only  
**Details:** chart above the related table

### 4.7 `file`

```json
{
  "type": "file",
  "file_id": "exp_9f",
  "format": "pptx",
  "file_name": "revenue_brief.pptx",
  "download_url": "/v1/exports/exp_9f",
  "size_bytes": 204800
}
```

**Chat:** download control · **Details → Downloads:** list entry  
Always use `download_url` with the Bearer token (or a short-lived signed URL if the API switches to SAS later).

**Every row of an earlier table** (the answer to "yes" after a `MORE_ROWS` offer, or "give me all the data
in Excel") is a `file` block with `"source": "result"`. It is not a stored export: `download_url` is the
result download endpoint, `file_id` and `request_id` name the earlier answer, and `row_count` is the number
of rows in the file. Nothing is re-run.

```json
{
  "type": "file",
  "source": "result",
  "file_id": "req_01HXYZ",
  "request_id": "req_01HXYZ",
  "format": "xlsx",
  "file_name": "results-req_01HX.xlsx",
  "row_count": 214,
  "download_url": "/v1/sessions/sess_1/results/req_01HXYZ/download?format=xlsx",
  "size_bytes": null
}
```

### 4.8 `notice`

Empty result, NOT_DOCUMENTED, truncation, azure-only, soft failures.

```json
{
  "type": "notice",
  "level": "warning",
  "code": "NOT_DOCUMENTED",
  "title": "Not in the Gold Layer ontology",
  "message": "This isn't documented in the Gold Layer ontology: <reason>. It's been logged for the data team."
}
```

| `level` | Typical use |
|---|---|
| `info` | `MORE_ROWS` (the Excel offer), `TRUNCATED` (row cap reached), azure-only (`LOCAL_UNSUPPORTED` / `UNAVAILABLE_LOCALLY`) |
| `warning` | Empty result, soft caveats |
| `error` | Failure after retries (no partial data) |

**Chat:** coloured callout · **Details:** —

`MORE_ROWS` follows a table whose `total_rows` is above the 10-row chat preview. Its `message` always ends
with the question `Would you like all <n> rows in Excel?`; a plain "yes" as the next message is answered
with a `file` block with `"source": "result"` (§4.7).

```json
{
  "type": "notice",
  "level": "info",
  "code": "MORE_ROWS",
  "title": "More rows available",
  "message": "This result has 214 rows and the chat shows the first 10. Would you like all 214 rows in Excel?"
}
```

### 4.9 `clarification`

Graph paused for a choice or missing parameters.

```json
{
  "type": "clarification",
  "question": "By \"price\" do you mean agreement, realized, list, base or Base-6 price?",
  "options": ["Agreement", "Realized", "List", "Base", "Base-6"],
  "allow_free_text": true,
  "kind": "ambiguity_resolution"
}
```

**Chat:** question + option buttons; free-text still posts to `POST .../resume` with `{ "answer": "<choice or text>" }`  
**Details:** —

### 4.10 `email`

A ready-to-send business email drafted over an earlier answer ("draft an email to the sales team about this").
Nothing is sent: the user copies it or opens it in their mail client. Usually preceded by a short `text` block.

```json
{
  "type": "email",
  "subject": "Agreement 0000012345: agreement prices as of 2026-10-19",
  "to": "sales team",
  "body_text": "Hi team,\n\nI reviewed the agreement prices ...\n\nBest regards,\n[Your name]",
  "markdown": "**Subject:** Agreement 0000012345: ...\n\nHi team, ..."
}
```

| Field | Type | Notes |
|---|---|---|
| `subject` | string | Subject line. |
| `to` | string \| null | Who the user said it is for (free text, not an address). |
| `body_text` | string | Plain text for copy / `mailto:` (greeting, paragraphs, key figures, closing, sign-off). |
| `markdown` | string | Subject + body for clients that render Markdown. |

**Chat:** an email card (subject, body) with **Copy** and **Open in email app** (`mailto:?subject=…&body=…`).  
**Details:** —

---

## 5. Column / field metadata

Attached to every `scalar`, each `record.fields[]` entry, and each `table.columns[]` entry:

| Field | Values / notes |
|---|---|
| `label` | Human label |
| `value_type` | `integer` \| `decimal` \| `float` \| `string` \| `date` \| `boolean` |
| `semantic_type` | `currency` \| `unit_price` \| `percent` \| `quantity` \| `count` \| `identifier` \| `code` \| `category` \| `date` \| `flag` \| `text` \| `measure` |
| `unit` | optional string |
| `currency` | optional ISO code / symbol **only when known** |
| `precision` / `scale` | for decimals; for percent, `scale` may be `"ratio"` or `"percent"` |
| `code_meaning` | optional tooltip text for documented codes (e.g. `ZBPR`) |

### UI layout hints from metadata (do not reformat)

| `semantic_type` | Presentation |
|---|---|
| `identifier`, `code` | Monospace, left-aligned, never number-format |
| `currency`, `unit_price`, `quantity`, `count`, `measure`, `percent` | Right-align; show `d` as-is |
| `date` | Left-align |
| `flag` / `boolean` | Compact badge or yes/no from `d` |
| `category`, `text` | Default body text |

---

## 6. Display rules (non-negotiable)

1. **Identifiers keep leading zeros.** `CUSTOMER_NUM`, `AGREEMENT_NUM`, `PROD_NUM` are strings. Show `0000012345`, never `12,345`.
2. **Decimals stay exact.** `decimal(18,6)` arrives as a **string** in `v`. Show `d`; copy/download from `v`.
3. **Do not guess percent scale.** If the API meant a percent, `d` already includes `%`. If scale is unknown, `d` is a plain number — do not append `%`.
4. **No assumed currency.** Only show a symbol/code when the payload includes one.
5. **NULL → "—".**
6. **Codes:** show `d`; if `code_meaning` is present, put it in a tooltip.
7. **Escaping:** escape `|`, `<`, `>`, backticks, and Markdown link syntax before injecting into Markdown/HTML so cell data cannot inject markup.
8. **Unknown block `type`:** render a collapsed `<pre>` / accordion with the raw JSON and label “Unrecognised response type”. Continue rendering sibling blocks.

---

## 7. `grounding_trace`

Built by the API (not the LLM). Suggested Details → Grounding panel:

```ts
type GroundingTrace = {
  objects: string[];
  metrics: string[];
  formulas: string[];
  filters: string[];
  joins: string[];
  as_of: string | null;
  row_count: number | null;
  truncated: boolean;
  data_mode: "local_mirror" | "fabric" | null;
  sql: string | null;          // also drive the SQL tab
  caveats: string[];
};
```

- **SQL tab:** show `grounding_trace.sql` (T-SQL). In local mode the API may also expose a transpiled SQLite string later — if present, show both, labelled.
- Do not invent grounding fields client-side.

---

## 8. Recommended React rendering pattern

```ts
// renderers/index.ts
type RenderResult = {
  chat: React.ReactNode;
  details?: Partial<{ results: React.ReactNode; sql: React.ReactNode; downloads: React.ReactNode }>;
};

type BlockRenderer = (block: any, ctx: TurnContext) => RenderResult;

const RENDERERS: Record<string, BlockRenderer> = {
  text: renderText,
  scalar: renderScalar,
  record: renderRecord,
  list: renderList,
  table: renderTable,
  chart: renderChart,
  file: renderFile,
  notice: renderNotice,
  clarification: renderClarification,
};

export function renderBlocks(blocks: any[], ctx: TurnContext) {
  return blocks.map((block, i) => {
    const render = RENDERERS[block?.type] ?? renderUnknown;
    try {
      return <Fragment key={block.id ?? i}>{render(block, ctx).chat}</Fragment>;
    } catch {
      return <Fragment key={block.id ?? i}>{renderUnknown(block, ctx).chat}</Fragment>;
    }
  });
}
```

**Details aggregation:** fold each block’s optional `details` into Results / SQL / Downloads for the selected `request_id`.

**Progress:** map SSE `progress` events to a step list; mark done when `done` arrives.

**Clarification resume:**

```http
POST /v1/sessions/{session_id}/resume
Content-Type: application/json
Authorization: Bearer …

{ "answer": "Agreement" }
```

---

## 9. Worked examples

### 9.1 Scalar count

```json
{
  "payload_version": "1.0",
  "status": "answer",
  "request_id": "req_count",
  "as_of": "2026-10-18",
  "blocks": [
    {
      "type": "scalar",
      "label": "Current agreements",
      "value": { "v": "1284", "d": "1,284" },
      "value_type": "integer",
      "semantic_type": "count",
      "as_of": "2026-10-18"
    }
  ],
  "grounding_trace": {
    "objects": ["dbo.dim_agreement"],
    "metrics": ["current_agreement_count"],
    "formulas": [],
    "filters": ["status = 'CURRENT'"],
    "joins": [],
    "as_of": "2026-10-18",
    "row_count": 1,
    "truncated": false,
    "data_mode": "local_mirror",
    "sql": "SELECT COUNT(*) AS n FROM dbo.dim_agreement WHERE status = 'CURRENT'",
    "caveats": []
  },
  "files": []
}
```

### 9.2 Mixed: text + table + truncation notice

```json
{
  "payload_version": "1.0",
  "status": "answer",
  "request_id": "req_rev",
  "as_of": "2026-10-18",
  "blocks": [
    {
      "type": "text",
      "markdown": "Revenue over the 12 months to 2026-10-18 by agreement:"
    },
    {
      "type": "table",
      "title": "Revenue by agreement",
      "columns": [
        { "key": "AGREEMENT_NUM", "label": "Agreement #", "value_type": "string", "semantic_type": "identifier" },
        { "key": "revenue", "label": "Revenue", "value_type": "decimal", "semantic_type": "currency", "currency": "USD" }
      ],
      "rows": [
        [
          { "v": "0000012345", "d": "0000012345" },
          { "v": "184233.410000", "d": "184,233.41" }
        ]
      ],
      "row_count_shown": 1,
      "total_rows": 214,
      "truncated": true,
      "next_page_url": "/v1/sessions/s1/results/req_rev?page=2&page_size=50",
      "download_urls": {
        "csv": "/v1/sessions/s1/results/req_rev/download?format=csv",
        "xlsx": "/v1/sessions/s1/results/req_rev/download?format=xlsx"
      }
    },
    {
      "type": "notice",
      "level": "info",
      "code": "MORE_ROWS",
      "title": "More rows available",
      "message": "This result has 214 rows and the chat shows the first 10. Would you like all 214 rows in Excel?"
    }
  ],
  "grounding_trace": { "objects": ["dbo.fact_agreement_item"], "metrics": ["last_12_months_revenue"], "formulas": [], "filters": [], "joins": [], "as_of": "2026-10-18", "row_count": 214, "truncated": true, "data_mode": "local_mirror", "sql": "SELECT …", "caveats": [] },
  "files": []
}
```

### 9.3 Clarification

```json
{
  "payload_version": "1.0",
  "status": "clarification",
  "request_id": "req_price",
  "as_of": null,
  "blocks": [
    {
      "type": "clarification",
      "kind": "ambiguity_resolution",
      "question": "By \"price\" do you mean agreement, realized, list, base or Base-6 price?",
      "options": ["Agreement", "Realized", "List", "Base", "Base-6"],
      "allow_free_text": true
    }
  ],
  "grounding_trace": null,
  "files": []
}
```

### 9.4 NOT_DOCUMENTED

```json
{
  "payload_version": "1.0",
  "status": "not_documented",
  "request_id": "req_nd",
  "as_of": null,
  "blocks": [
    {
      "type": "notice",
      "level": "warning",
      "code": "NOT_DOCUMENTED",
      "title": "Not documented",
      "message": "This isn't documented in the Gold Layer ontology: no metric for 'galaxy share'. It's been logged for the data team."
    }
  ],
  "grounding_trace": null,
  "files": []
}
```

### 9.5 Unknown block (UI behaviour)

If the API later sends `{ "type": "heatmap", ... }`, React must still render siblings and show:

> Unrecognised response type  
> ```json
> { "type": "heatmap", … }
> ```

---

## 10. Migration note (current API → this contract)

**As of now**, SSE `answer` looks like:

```json
{
  "request_id": "…",
  "status": "answered",
  "answer": "plain markdown string",
  "trace": { "objects": [], "sql": "…", … },
  "files": []
}
```

Clarification / not_documented / error are **separate SSE event names** with flatter bodies (`question`, `message`, `code`+`message`).

**Target:** one envelope with `payload_version` + `blocks[]` on the terminal event (and on stored messages). Until the API ships that:

1. Treat plain `answer` string as a synthetic `{ type: "text", markdown: answer }`.
2. Map `clarification.question` → `{ type: "clarification", … }`.
3. Map `not_documented` / `error` → `{ type: "notice", … }`.
4. Keep fetching Results via `GET .../results/{request_id}` for the grid.
5. Prefer `payload_version === "1.0"` when present; fall back to the synthetic mapping above.

Feature-detect:

```ts
function isTypedPayload(data: any): data is TypedEnvelope {
  return data?.payload_version === "1.0" && Array.isArray(data?.blocks);
}
```

---

## 11. Acceptance checklist for the React client

- [ ] Renders `text`, `scalar`, `record`, `list`, `table`, `notice`, `clarification`, `file` from fixtures
- [ ] Mixed block answers render in order
- [ ] Unknown `type` → JSON fallback; other blocks still show
- [ ] Leading-zero identifiers never lose zeros
- [ ] Decimal `v` kept as string; UI shows `d` only
- [ ] Percent/`$` never invented client-side
- [ ] Cell values escaped (no HTML/script injection via data)
- [ ] Large tables show preview + Results paging + CSV/XLSX links
- [ ] Resume reloads stored envelopes and looks identical
- [ ] Clarification options call `POST .../resume`
- [ ] Progress events update live; turn freezes on `done`
- [ ] All API calls send Bearer JWT; no cross-user session access assumed

---

## 12. Fixture set the API team will publish

Use these as unit-test inputs for the renderer registry (mirror Gradio plan §11 step 3):

1. Scalar count  
2. Record (rebate + admin fee)  
3. List of product ids with leading zeros  
4. Small table  
5. Large truncated table (`total_rows` ≫ shown)  
6. Three `table` blocks (multi-result-set procedure)  
7. Empty-result `notice`  
8. `NOT_DOCUMENTED` notice  
9. Clarification with options  
10. Unknown block type  
11. Values containing `|`, `<script>`, backticks  
12. Mixed text + table + truncation notice  

Ask the API team for a `docs/fixtures/answer_payloads/*.json` pack when the envelope is implemented; until then, copy the examples in §9.

---

## 13. Contact / source of truth

- Contract owner: API (`api/nl2sql_api`)  
- UI consumers: Gradio (`ui/`) and React (this document)  
- Plan source: `Plan/improvement plan.md` §5.6  

When in doubt: **show `d`, trust `type`, never guess.**
