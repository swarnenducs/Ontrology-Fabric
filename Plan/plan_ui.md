# plan_ui.md — Gradio UI for the Fabric Gold Layer NL-to-SQL Assistant

> Companion to `plan.md` (rev 2.0). This plan adds a **Gradio web UI** with:
> 1. a **chat** panel that drives the LangGraph workflow (data questions, clarifications, CPQ procedures, exports), and
> 2. a **chat history** panel that lists past sessions with their **end-of-session summaries** and lets the user reopen or resume one.
>
> The UI works unchanged with `APP_ENV=local` (SQLite context store) and `APP_ENV=azure` (Azure SQL Database context store), because it reads and writes only through a service layer, never the databases directly.

---

## 1. Goals & Non-goals

**Goals**
- Conversational chat over the existing graph, with live progress (grounding → SQL → validation → execution).
- Clear handling of the three non-answer outcomes: **clarification** (graph `interrupt()`), **NOT_DOCUMENTED** and **failure after 3 attempts**.
- Show what the answer was based on: result table, SQL, and grounding trace (objects, formula, filters, as-of date).
- Download the PPT/PDF exports from the chat.
- A **history sidebar**: past sessions with title, date, summary, objects used and files. Users can open a summary, resume a session, or start a new one.
- Per-user history when deployed on Azure.

**Non-goals (this revision)**
- No editing of the ontology from the UI.
- No admin dashboards (the ontology backlog and evals stay as scripts/reports).
- No custom JavaScript front end; pure Gradio.

---

## 2. Gradio version & dependency

Add to `requirements.txt`:

```txt
gradio>=6.0,<7.0
```

Gradio 6 is the current major line. **Pin the exact minor version you develop against** and check these APIs against the docs for that version before coding: `gr.Blocks`, `gr.Sidebar`, `gr.Chatbot` message format and `ChatMessage` `metadata` (used for progress steps), `gr.Chatbot.like`, `gr.DownloadButton`, `gr.Request`, `demo.queue()`. The plan uses `gr.Blocks` instead of `gr.ChatInterface` because it needs a custom layout (sidebar + chat + detail tabs).

---

## 3. Directory additions

```text
src/
├── ui/
│   ├── __init__.py
│   ├── app_gradio.py          # Builds gr.Blocks layout, wires events, launch()
│   ├── components.py          # Small builders: history list, summary card, trace panel
│   ├── formatting.py          # Graph outputs → Chatbot messages / Markdown / DataFrame
│   ├── identity.py            # Resolve user_id (local default vs Azure Easy Auth headers)
│   └── theme.py               # gr.themes.* customisation + CSS
├── services/
│   ├── __init__.py
│   ├── chat_service.py        # start_session, run_turn (streamed), resume_after_clarify, end_session
│   └── history_service.py     # list_sessions, get_summary, load_thread_messages, generate_missing_summary
```

`app.py` (CLI) stays. Add an entry point: `python -m src.ui.app_gradio`.

**Rule:** `src/ui/*` talks only to the **REST API** (`plan.md` §11a) through an `httpx` client (`src/ui/api_client.py`), sending the user's JWT. It never imports the graph or the databases. The services in `src/services/` sit behind the API. This keeps the UI identical across `local` and `azure` and puts all authorization in one place. The Gradio app is mounted in the FastAPI process at `/ui`.

The sidebar also shows a small **context meter** from `GET /v1/sessions/{id}/context` (tokens used vs budget, number of compactions). When a compaction happens, the chat shows a short note ("Earlier turns were summarized to keep the conversation within limits").

---

## 4. Screen layout

```text
┌──────────────────────────┬──────────────────────────────────────────────────────────────┐
│ SIDEBAR (gr.Sidebar)      │ HEADER: "Gold Layer Assistant"   env badge: LOCAL | AZURE    │
│                           │         session id · as-of date of last answer               │
│ [+ New chat]              ├──────────────────────────────────────────────────────────────┤
│ 🔍 search summaries       │ CHAT (gr.Chatbot, messages format)                            │
│ ▾ Today                   │  user: What was revenue in the last 12 months by agreement…  │
│   • 12-mo revenue by agr… │  ▸ Grounding ✓  ▸ SQL generated  ▸ Validation ✓ ▸ Executed   │
│   • Margin accretive ch…  │  assistant: Revenue over the 12 months to 2026-10-18 was …    │
│ ▾ This week               │     [👍][👎]                                                  │
│   • Underpenetration … ⏳ │                                                               │
│ ▾ Older                   │  assistant (clarify): By "price" do you mean agreement,       │
│   • …                     │   realized, list, base or Base-6 price?                       │
│                           │   [Agreement] [Realized] [List] [Base] [Base-6]               │
│ ───────────────────────── ├──────────────────────────────────────────────────────────────┤
│ SELECTED SESSION          │ [ textbox ……………………………… ] [Send]  [Export PPT] [Export PDF]    │
│ Summary (Markdown)        │                                        [End session]          │
│ Objects used · Files      ├──────────────────────────────────────────────────────────────┤
│ [Resume] [Copy summary]   │ DETAILS (gr.Tabs) for the selected / last answer               │
│                           │  Results (gr.Dataframe) │ SQL (gr.Code, sql) │ Grounding trace │
│                           │  │ Downloads (gr.File list)                                   │
└──────────────────────────┴──────────────────────────────────────────────────────────────┘
```

- ⏳ marks sessions with no summary yet (ended without "End session", or still open).
- Example question chips under an empty chat (taken from `eval/golden_questions.yml`, items 1–8, 13).

---

## 5. Chat behaviour

### 5.1 Turn flow (`chat_service.run_turn`)
1. The user message is appended to the chatbot.
2. `graph.stream({...}, config={"configurable": {"thread_id": session_id}}, stream_mode="updates")` runs the graph.
3. Each node update becomes a collapsible **progress message** (Gradio `ChatMessage` with `metadata={"title": ..., "status": "pending"|"done"}`), e.g. "Grounding: 3 objects, metric `last_12_months_revenue`", "Validation: 0 errors, 1 warning", "Executed: 214 rows (as-of 2026-10-18)". Retries appear as "Correction attempt 2/3".
4. The final node output becomes the assistant message, and the **Details tabs** update:
   - Results → `gr.Dataframe` (first 500 rows; the row-cap notice when truncated)
   - SQL → `gr.Code(language="sql")` showing the T-SQL as generated (plus the transpiled SQLite text in `local`)
   - Grounding trace → Markdown: objects, metrics + formulas, filters/rules applied, warnings, as-of date, environment
5. The UI keeps a `gr.State` with `{session_id, last_result_ref, pending_interrupt}`.

### 5.2 Outcome handling

| Graph outcome | What the UI shows |
|---|---|
| Answer | Assistant message + Details tabs populated |
| `needs_clarification` (graph paused by `interrupt()`) | Assistant asks the clarifying question. When the ontology gives the options (`ambiguity_resolution`), they appear as **buttons**; the textbox also works. The next input calls `resume_after_clarify(session_id, answer)`, which runs `Command(resume=answer)` on the same `thread_id` |
| Missing procedure parameters | Same pattern: lists the missing documented parameters (e.g. `NEW_FRANCHISE`, `NEW_COT`, `NEW_COMMITMENT`) and resumes when supplied |
| `NOT_DOCUMENTED` | Neutral notice card: "This isn't documented in the Gold Layer ontology: <reason>. It's been logged for the data team." No SQL tab |
| Failure after 3 attempts | Error card with the last validation/DB error (collapsed) and a "Rephrase" hint; no partial data shown |
| `LOCAL_UNSUPPORTED` / `UNAVAILABLE_LOCALLY` | Info card: "Available only in the Azure environment" (shown in `local` only) |

### 5.3 Exports
- The **Export PPT / Export PDF** buttons send the `export_ppt` / `export_pdf` intent (users can also type "export this to PowerPoint").
- The returned file paths appear in the Downloads tab and as a `gr.DownloadButton` in the chat. Downloads are served only from `data/exports/<user_id>/<session_id>/`, with that folder passed to `launch(allowed_paths=[...])`. Never expose all of `data/`.

### 5.4 Feedback
- `gr.Chatbot.like` stores 👍/👎 plus an optional comment in a new `AnswerFeedback` table (`id`, `user_id`, `session_id`, `request_id`, `rating`, `comment`, `created_at`). This is a cheap source of new golden-eval cases.

### 5.5 Ending a session
- **End session** button (or typing "end session" / "/exit") → `end_session` intent → `summarize_session` → `SessionSummary` saved → the sidebar refreshes and the new summary is selected.
- **New chat** while the current session has turns and no summary: summarize it in the background (`history_service.generate_missing_summary`) so it doesn't stay ⏳. The UI doesn't wait for it.

---

## 6. History panel

### 6.1 Data (`history_service`)
- `list_sessions(user_id, query=None, limit=50)` → rows grouped as Today / This week / Older:
  - `session_id`, `title`, `started_at`, `last_activity_at`, `turn_count`, `has_summary`, `objects_used`, `files_generated`
  - Source: `SessionSummary` left-joined to an aggregate over `ChatSessionLog`, so open sessions without a summary also appear.
  - `title`: first user prompt truncated to ~60 characters (a stored `title` column, set on the first turn, avoids recomputing).
  - Search: case-insensitive `LIKE` over title and `summary_text`. This works the same in SQLite and Azure SQL; full-text search can come later.
- `get_summary(session_id, user_id)` → summary Markdown, key metrics, objects used, NOT_DOCUMENTED requests, clarifications given, files.
- `load_thread_messages(session_id, user_id)` → the message list from the checkpointer (`graph.get_state(config)`), converted to Chatbot messages for **Resume**.
- Every query filters by `user_id`, so one user can never open another user's session.

### 6.2 Interactions
- Click a session → the "Selected session" card shows its summary (read-only); the chat is untouched.
- **Resume** → loads the thread's messages into the chat and sets `session_id` to that thread. New turns continue the same LangGraph thread (checkpoints in SQLite or Azure SQL DB).
- **Copy summary** → copies the Markdown to the clipboard.
- The sidebar refreshes after each turn, on End session, and on New chat.

---

## 7. Identity & multi-user

| | `APP_ENV=local` | `APP_ENV=azure` |
|---|---|---|
| User identity | Fixed `user_id="local-dev"` (overridable with `UI_LOCAL_USER`); the UI gets an HS256 dev JWT from `POST /auth/dev-token` | **Entra ID** via App Service / Container Apps built-in authentication ("Easy Auth"). `identity.py` reads the signed-in user's access token for the API audience (from the Easy Auth token store) through `gr.Request` and forwards it as `Authorization: Bearer` |
| Unauthenticated request | n/a | Rejected. The app refuses to start in `azure` unless `UI_REQUIRE_AUTH=true` |
| Sharing | `share=False` always | `share=False`; reached only through the authenticated ingress |

Never set `share=True`. It creates a public Gradio link, and this app returns commercially sensitive pricing data.

**Change required in `plan.md` §9:** add `user_id String(128)` (indexed) and `title String(200)` to `ChatSessionLog` and `SessionSummary`, and add the `AnswerFeedback` table. `thread_id` stays equal to `session_id`. The `user_id` → `session_id` ownership is checked in the services before any checkpoint is loaded.

---

## 8. Concurrency & performance

- `demo.queue(default_concurrency_limit=8)` (tune it). Each event runs the graph in a worker. Use generator handlers so progress streams without blocking.
- One compiled graph per process. Checkpointer/engine objects come from `config.py`: SQLite uses `check_same_thread=False` + WAL; Azure SQL uses the pooled engine from `context_engine.py`.
- The Dataframe receives only the first 500 rows; the full capped result goes to exports.
- Sidebar queries are indexed on `(user_id, last_activity_at)`.

---

## 9. Configuration (`.env` additions)

```
UI_HOST=127.0.0.1          # 0.0.0.0 only inside the Azure container
UI_PORT=7860
UI_TITLE=Gold Layer Assistant
UI_LOCAL_USER=local-dev
UI_REQUIRE_AUTH=false      # must be true when APP_ENV=azure
UI_MAX_TABLE_ROWS=500
UI_HISTORY_PAGE_SIZE=50
```

---

## 10. Deployment (azure)

- Container image: app + ODBC Driver 18 + `gradio`, started with `python -m src.ui.app_gradio`.
- Host on **Azure App Service** or **Azure Container Apps** with built-in authentication (Entra ID) turned on and "require authentication" set.
- The app's **managed identity** gets read-only access to Fabric and read/write to the Azure SQL context database (the two separate identities from `plan.md` §1.1 can be one managed identity per database role, or two user-assigned identities).
- Secrets (Azure OpenAI keys if not using Entra auth) come from Key Vault references, not the image.
- Exports: local disk is fine for a single instance. With more than one instance, move `data/exports/` to Azure Blob Storage and serve downloads through short-lived SAS links. (This is an option for later, not in scope now.)
- Sticky sessions are not required, because session state lives in the checkpointer, not in process memory.

---

## 11. Build sequence (Cursor)

1. **Services first:** `chat_service.py` (wrap the compiled graph: `run_turn` as a generator over `stream_mode="updates"`, `resume_after_clarify`, `end_session`) and `history_service.py`. Unit-test them without Gradio against the local SQLite context store.
2. **Schema update:** Alembic migration adding `user_id`, `title`, `AnswerFeedback` (applies to SQLite and Azure SQL).
3. **Formatting:** `formatting.py` converts graph node updates → progress messages and final state → answer, Dataframe, SQL and trace Markdown.
4. **Layout:** `app_gradio.py` with sidebar, chat, input row, details tabs; wire send, clarify buttons, export, end session, new chat, history select, resume, like.
5. **Identity:** `identity.py` with the local default and Easy Auth header parsing; startup guard for `azure`.
6. **Local test pass** (`APP_ENV=local`):
   - Golden questions 1–8 return answers with all tabs filled
   - Q10 ("price of SKU…") shows clarify buttons and resumes correctly
   - Q9 (margin accretive) shows `UNAVAILABLE_LOCALLY`
   - Q11 shows NOT_DOCUMENTED and creates a backlog row
   - Export PPT/PDF downloads work
   - End session → summary appears in the sidebar; Resume reloads the thread and continues it
   - Restart the app → history and Resume still work (state is in the checkpointer, not memory)
7. **Azure test pass** (`APP_ENV=azure`): the same checks, plus two different signed-in users who cannot see each other's sessions or download each other's files.
8. **UI tests:** use `gradio_client` against a running local instance for the main flows (send → answer, clarify → resume, end session → summary listed).

---

## 12. Acceptance criteria

- A user can ask, clarify, get an answer with SQL and grounding trace, export PPT/PDF and end the session without leaving the page.
- Every ended session appears in the sidebar with its summary, and sessions closed without "End session" get a summary automatically.
- Resuming a session continues the same LangGraph thread after an app restart, in both `local` and `azure`.
- In `azure`, unauthenticated access is impossible and users only ever see their own sessions and files.
- Switching `APP_ENV` requires no change in `src/ui/`.
