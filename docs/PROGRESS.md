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
| 11 | REST API with JWT & admin key (milestone) | DONE | 2026-12-03 | staged | mcp_server 416/0 (1 new), api 390/0 (129 new), 10 skipped, ui 11/0, system 3/0 | Reindex only reports (Q11-1); rate limits per instance (D11-9); azure auth tested with a local RSA key + stubbed JWKS; migration 0003 adds backlog triage |
| 12 | Gradio UI | TODO | | | | |
| 13 | Golden eval & full local validation | TODO | | | | |
| 14 | Azure readiness (final) | TODO | | | | |

## Where things stand (after Phase 11, 2026-12-03)

**Working end to end today (local mode, no Azure):** a question goes in; the retriever builds an evidence context from the ontology; the prompts route, ground, generate T-SQL; the validator checks it; the executor runs it read-only on the local mirror. 14 real-model checks prove this chain works for four golden questions. The MCP server (Phase 8) now offers all of this as seven tools over HTTP, plus PPTX/PDF reports. The LangGraph workflow (Phase 9) now drives a whole conversation through those tools: intent, grounding with clarification questions, SQL generation with up to 3 corrections, answers with a grounding trace, procedures, describe, PPTX/PDF exports and the end-of-session summary, with the context budget and compaction. The services (Phase 10) add sessions per user, one turn at a time per session, soft delete, and every summary trigger (end, new session, idle) with retries, idempotency and accuracy checks. The REST API (Phase 11) puts all of it behind `/v1` (JWT, SSE streaming of each turn) and `/admin` (admin key + Admin role), with one error shape, an audit row per request, rate limits, CORS and an OpenAPI snapshot. What is still missing: the UI (Phase 12).

**Layout (Phase 7b):** three projects that share no code, each movable to its own repository: `mcp_server/` (ontology, retrieval, SQL, Gold data), `api/` (prompts, workflow, context store, REST + auth) and `ui/` (Gradio, calls the REST API). `system_tests/` checks them together. Run each project's tests from its folder: `../.venv/Scripts/python -m pytest`.

| Area | Done | Where |
|---|---|---|
| Config & harness | Typed settings per project (`local` / `azure`), each project's `.env` holds only its own keys; test markers and gates, stub LLM, JWT test tokens; admin keys stored only as SHA-256 hashes | `*/…/config.py`, `*/tests/conftest.py` |
| LLM | Provider-agnostic factories: chat in the API (currently `gpt-5.5`), embeddings in the MCP server (`text-embedding-3-small`) | `api/nl2sql_api/llm/`, `mcp_server/fabric_mcp/llm/` |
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
| UI | Settings only so far (separate process, REST client to come in Phase 12) | `ui/nl2sql_ui/` |

**Tests:** default runs: mcp_server 416, api 390 (10 skipped: the SQL Server parts of CM-05/CM-07, no SQL Server here), ui 11, system_tests 3, all passing. On demand (`-m real_llm`): mcp_server 11 (real embeddings), api 1 (chat smoke), system_tests 14 (prompts end to end), all passing.

**Not verified yet:** anything against real Azure (SQL, Azure OpenAI, Entra; Entra tokens are simulated with a local key); views and procedures stay listed but unusable until the workbook arrives (OI-01).

**Waiting on you:** Q11-1 (should reindex rebuild on the MCP server?), C2 (untyped key columns), C6/C7 (`chat_sessions` / `export_files` tables), the workbook, dynaconf vs pydantic-settings, the two undocumented views (`vw_AgentView_ComplianceShortfall_PriceOffse`, `vw_customer_revenue`), and whether azure mode must use only Azure OpenAI.
