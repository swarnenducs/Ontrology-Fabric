# Progress

Checkpoint mode: `per_phase`

| Phase | Name | Status | Date | Commit | Tests (pass/fail) | Open issues |
|---|---|---|---|---|---|---|
| 0 | Read, reconcile, plan of record | DONE | 2026-12-03 | b66ced3 | n/a | Python not installed; YAML not machine-parsed yet; workbook absent; questions in IMPLEMENTATION_NOTES §5 |
| 1 | Scaffold, configuration, test harness | DONE | 2026-12-03 | 37a9feb | 25/0 | C2, C6/C7 confirmations still open; workbook absent |
| 2 | Ontology ingestion & integrity (+ LLM factory) | DONE | 2026-12-03 | b0a41fb | 118/0 | NL-07 passes with 10 waivers; new ontology defects OI-18 (YAML split types), OI-19 (undocumented view in a metric); workbook absent |
| 3 | Local mirror & synthetic data | DONE | 2026-12-03 | 939ee85 | 151/0 (33 new) | Value conventions of undocumented columns are synthetic choices (D3-6) |
| 4 | SQL layer | DONE | 2026-12-03 | 895f25e | 277/0 (126 new) | Azure engine tested offline only; views not queryable until workbook (OI-01); LOCAL_UNSUPPORTED for PERCENTILE/APPLY/PIVOT |
| 5 | Retrieval | DONE | 2026-12-03 | 531b4ab | 344/0 (67 new) + 10/0 real-embedding | Views/procedures listed but not usable until the workbook arrives; distance ceiling 0.75 to be tuned in the Phase 13 eval |
| 6 | Context store & checkpointers (milestone) | DONE | 2026-12-03 | 28508ed | 380/0 (36 new), 10 skipped | SQL Server legs of CM-05/CM-07 unverified (no Docker / SQL Server); C6/C7 tables built pending confirmation |
| 7 | Prompt registry | DONE | 2026-12-03 | 9cf33d3 | 445/0 (65 new), 10 skipped + 14/0 real-LLM | Prompt quality beyond these checks measured in the Phase 13 eval; clarification matching needs every word of an option ("ASP" alone does not pick "realized price or ASP") |
| 7b | Split into three independent projects (user request) | DONE | 2026-12-03 | d7be4d1 | mcp_server 333/0, api 134/0 (10 skipped), ui 11/0, system 1/0; real: 14 + 11 + 1 | How full results reach the report tools across processes (Phase 8); per-project locks when a project moves out |
| 8 | FastMCP server | DONE | 2026-12-03 | 89894ff | mcp_server 415/0 (82 new), api 143/0 (9 new), 10 skipped, ui 11/0, system 1/0 | Procedures run nowhere until signatures arrive (OI-01); Entra auth tested with local keys only; UI theme recorded for Phase 12 |
| 9 | LangGraph workflow | DONE | 2026-12-03 | fe297e6 | mcp_server 415/0, api 216/0 (73 new), 10 skipped, ui 11/0, system 3/0 (2 new) | Session ownership checks, locks and summary retries are Phase 10; grounding flags are pattern-based (D9-9) |
| 10 | Services (chat, history, context, summaries) | DONE | 2026-12-03 | 859da04 | mcp_server 415/0, api 261/0 (45 new), 10 skipped, ui 11/0, system 3/0 | API-facing variants of CM/SUM tests come with the REST layer (Phase 11); CM-32 (nightly) not run; migration 0002 adds lease columns |
| 11 | REST API with JWT & admin key (milestone) | DONE | 2026-12-03 | 2877752 | mcp_server 416/0 (1 new), api 390/0 (129 new), 10 skipped, ui 11/0, system 3/0 | Reindex only reports (Q11-1); rate limits per instance (D11-9); azure auth tested with a local RSA key + stubbed JWKS; migration 0003 adds backlog triage |
| 12 | Gradio UI | DONE | 2026-12-03 | 4139b67 | mcp_server 416/0, api 393/0 (3 new), 10 skipped, ui 57/0 (46 new), system 4/0 (1 new); manual run with the real model | Exact brand colours to confirm (D12-10); the API gained a results route and `x-sse-events` (D12-2); manual run found and fixed 3 defects (D12-5, D12-8, D12-9) |
| 13 | Golden eval & full local validation | DONE | 2026-12-04 | 78b740f | eval 7/0; api e2e 5/0; system +2 gate_pr; real_llm smoke Q1/Q10/Q11/Q13 pass; full 15-Q eval: NL-02/04/05/06 met on clean run, NL-01 fixed after overlay detect bug, NL-03 below target (see notes) | NL-03 result-match < 85% (model SQL shape ≠ reference); provider rate limits blocked a clean re-run; workbook still absent |
| 13b | Typed answer payloads (§5.6) | DONE | 2026-12-04 | | api gate_pr 401/0 (10 skip); ui gate_pr 63/0; payload + renderer unit tests | React clients use `docs/typed_answer_payload_contract.md` |
| 14 | Azure readiness (final) | DONE | 2026-12-04 | | Dockerfiles written; `pytest -m env_azure --collect-only` → 10 A tests; drift script green on local mirror | **No Docker on this machine** — image build not run; no live Azure |

## Where things stand (after Phase 14, 2026-12-04)

**Working end to end today (local mode, no Azure):** Phase 12–13 stack, plus **typed answer payloads** (improvement plan §5.6). Every terminal SSE event can carry `payload_version: "1.0"` + ordered `blocks` (`text` / `scalar` / `record` / `list` / `table` / `notice` / `clarification` / `file`); values are `{v,d}` formatted on the API. Resume returns the same envelope on assistant messages. Results support paging metadata + `GET …/results/{id}/download?format=csv|xlsx`. Gradio renders via `ui/nl2sql_ui/renderers.py` (unknown types → JSON fallback). Contract for the React UI team: `docs/typed_answer_payload_contract.md`.

**Azure readiness (Phase 14, packaging only):** root `Dockerfile` (targets `mcp` / `api` / `ui`, ODBC Driver 18), `docker-compose.yml`, `scripts/startup.sh`, `scripts/check_fabric_drift.py` (0 errors vs local mirror), `docs/DEPLOY_AZURE.md`, `docs/RELEASE_CHECKLIST.md` (§E). `pytest -m env_azure --collect-only` in `api/` lists the 10 MSSQL/CM-07 A tests. **Docker is not installed here**, so the image build exit criterion is unimplemented on this host; live Azure legs remain unverified.

**Layout (Phase 7b):** three projects that share no code, each movable to its own repository: `mcp_server/` (ontology, retrieval, SQL, Gold data), `api/` (prompts, workflow, context store, REST + auth) and `ui/` (Gradio, calls the REST API). `system_tests/` checks them together. Run each project's tests from its folder: `../.venv/Scripts/python -m pytest`.

**Run it locally:** from repo root, `.\ALL_APP_RUN.cmd` (Windows; use `.cmd` if ExecutionPolicy blocks `.ps1`) or `./ALL_APP_RUN.sh` (Linux/macOS) — starts MCP :8001, API :8000, UI :7860 after `alembic upgrade head`. Or three terminals: `mcp_server/` → `python -m fabric_mcp.server` · `api/` → `alembic upgrade head` then `python -m nl2sql_api.rest` · `ui/` → `python -m nl2sql_ui` → http://127.0.0.1:7860. See `docs/FINAL_REPORT.md`.

| Area | Done | Where |
|---|---|---|
| Config & harness | Typed settings per project (`local` / `azure`), each project's `.env` holds only its own keys; test markers and gates, stub LLM, JWT test tokens; admin keys stored only as SHA-256 hashes | `*/…/config.py`, `*/tests/conftest.py` |
| LLM | Provider-agnostic factories: chat in the API (currently `gpt-4o-mini` for local cost), embeddings in the MCP server (`text-embedding-3-small`) | `api/nl2sql_api/llm/`, `mcp_server/fabric_mcp/llm/` |
| Ontology | YAML loaded, typed and integrity-checked (NL-07, 10 documented waivers); synonym, object, column and condition-code indexes; join graph with canonical paths | `mcp_server/fabric_mcp/ontology/` |
| Local data | Synthetic Gold mirror, 11 tables, ~32k rows, deterministic (seed 42) + meta file. **Committed**; rebuild with `mcp_server/scripts/seed_gold_mirror.py` | `mcp_server/data/` |
| SQL layer | T-SQL validator (read-only, allow-listed objects, row cap, ontology rules), T-SQL → SQLite rewrite (dates, TRY_CAST, string +, DATEADD day-zero), read-only executor; Azure engine tested offline only | `mcp_server/fabric_mcp/sql/` |
| Retrieval | Lexical pins + Chroma vector candidates + join expansion; NOT_DOCUMENTED for unknown objects, columns and codes; earlier clarifications pin the chosen meaning. Chroma index **committed**; readers use a git-ignored working copy | `mcp_server/fabric_mcp/ontology/retriever.py`, `vector_index.py` |
| Context store | Session, turn, summary, snapshot, audit, feedback, backlog and export tables through Alembic; SQLite locally, Azure SQL later; checkpoint saver for SQL Server tested against SqliteSaver (CM-05) | `api/nl2sql_api/db/`, `api/migrations/` |
| Prompts | 10 versioned prompts with Pydantic outputs, no built-in schema knowledge, user text fenced; `PromptRunner` with the stub's interface; tests use ontology fixtures exported by the MCP server | `api/nl2sql_api/prompts/` |
| MCP server | Seven typed tools over streamable HTTP (loopback-only locally, Entra JWT + allowed client ids in azure); SQL re-validated on the server; procedures only with documented signatures; PPTX/PDF reports from inline results with a Definitions & Method page and confidentiality footer | `mcp_server/fabric_mcp/server.py`, `tools/`, `reports/` |
| Workflow | LangGraph graph per plan §11 (+ describe branch), interrupts for clarifications and parameters, shared 3-attempt correction loop, NOT_DOCUMENTED and failure paths, context budget + compaction with snapshots, results stored outside the checkpoint, exports through the MCP report tools | `api/nl2sql_api/graph/` |
| Services | Owner-checked sessions (404 for others), session lease for one turn at a time, history with final/provisional/pending labels, summaries: idempotent, retried, checked for invented numbers/objects/rows, background jobs that survive restarts; admin service (backlog triage, retention purge, health) | `api/nl2sql_api/services/` |
| REST API | `/v1` user routes (SSE turns, resume, exports + owner-only download, feedback, context meter), `/admin` routes, `/health`, `/ready`, local `/auth/dev-token`; HS256 locally, Entra RS256 + JWKS in azure; admin key hashed + constant-time + rotation; 404 for foreign ids; audit log; rate limits; CORS; `/docs` rules; `api/openapi.json` snapshot. Run: `python -m nl2sql_api.rest` | `api/nl2sql_api/rest/` |
| UI | Gradio app as a separate process (`python -m nl2sql_ui`, port 7860): REST/SSE client with token renewal (dev token locally, Easy Auth header in azure), sidebar history + search + summary card + resume, chat with progress steps and clarification buttons, Details tabs, exports downloaded through the API, thumbs feedback, context meter; tested against a fake API that checks every reply against the API's OpenAPI document | `ui/nl2sql_ui/` |
| Golden eval | 15 questions, NL-01…NL-06 scoring, alias-tolerant result compare, CLI + admin hook | `eval/`, `api/nl2sql_api/services/eval_bridge.py` |
| Typed answers (§5.6) | API builds blocks + `{v,d}`; SSE/history envelope; CSV/XLSX download; Gradio renderer registry | `api/…/answer_payload.py`, `ui/…/renderers.py`, `docs/typed_answer_payload_contract.md` |
| Business conversation | Business-language answers, explanations and key points; draft an email over an earlier answer; 10-row table preview with an offer of every row in Excel ("yes" downloads it); Copilot-style Gradio layout; no emojis | `api/…/graph/nodes.py`, `api/…/prompts/packs/`, `ui/nl2sql_ui/` |
| React UI | Vite + React + TypeScript client for the same REST API (chat, history, typed blocks, Excel offer, email card, details drawer, exports, feedback); `npm run dev` on port 5173 | `web/` |
| Answer accuracy | Temperature 0 + seed; SQL shape rules; `review_result` (code checks + model reviewer, one corrected query, then a caution); report formats follow the user's words | `api/nl2sql_api/graph/nodes.py`, `followup_routing.py`, `prompts/packs/RESULT_REVIEW_PROMPT.md` |
| Conversation eval | 16 real-model conversations (C01–C05 are real misses) scored per turn, before/after reports | `eval/conversation_cases.yml`, `eval/run_conversations.py`, `eval/reports/` |
| Run everything | `ALL_APP_RUN.cmd` starts MCP, API, Gradio and the React app; `-Stop` stops all four | `ALL_APP_RUN.ps1`, `.cmd`, `.sh` |
| Stop and edit | `POST /v1/sessions/{id}/stop`; Stop button and question edit in React and Gradio | `api/nl2sql_api/rest/routes_v1.py`, `web/src/App.tsx`, `ui/nl2sql_ui/app_gradio.py` |
| Analyst agent | Writes, runs, checks and refines queries with tools over MCP; behind `ANALYST_AGENT_ENABLED`; 11 stub-model scenarios | `api/nl2sql_api/graph/analyst_agent.py`, `Plan/analyst_agent_plan.md` |
| Interview preparation | Overview, architecture, code flows, decisions, accuracy, questions | `interview_prep/` |
| Azure packaging | Multi-target Dockerfile (ODBC 18), compose, startup, Fabric drift script, deploy + release docs | `Dockerfile`, `scripts/`, `docs/DEPLOY_AZURE.md`, `docs/RELEASE_CHECKLIST.md` |

**Tests:** `api` gate_pr 401 passed (10 skipped: SQL Server CM-05/CM-07); `ui` gate_pr 63 passed; mcp drift script green locally. On demand (`-m real_llm` / `python -m eval`). `pytest -m env_azure --collect-only` → 10 A tests in `api/`.

**Not verified yet:** Docker image build (no Docker on this machine); anything against real Azure (SQL, Fabric, Entra, Azure OpenAI); views/procedures until the workbook (OI-01).

**Waiting on you:** the exact brand colour codes for the UI (D12-10), Q11-1 (should reindex rebuild on the MCP server?), C2 (untyped key columns), C6/C7 (`chat_sessions` / `export_files` tables), the workbook, dynaconf vs pydantic-settings, the two undocumented views (`vw_AgentView_ComplianceShortfall_PriceOffse`, `vw_customer_revenue`), and whether azure mode must use only Azure OpenAI.
