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
| 7 | Prompt registry | DONE | 2026-12-03 | staged | 445/0 (65 new), 10 skipped + 14/0 real-LLM | Prompt quality beyond these checks measured in the Phase 13 eval; clarification matching needs every word of an option ("ASP" alone does not pick "realized price or ASP") |
| 8 | FastMCP server | TODO | | | | |
| 9 | LangGraph workflow | TODO | | | | |
| 10 | Services (chat, history, context, summaries) | TODO | | | | |
| 11 | REST API with JWT & admin key (milestone) | TODO | | | | |
| 12 | Gradio UI | TODO | | | | |
| 13 | Golden eval & full local validation | TODO | | | | |
| 14 | Azure readiness (final) | TODO | | | | |

## Where things stand (after Phase 7, 2026-12-03)

**Working end to end today (local mode, no Azure):** a question goes in; the retriever builds an evidence context from the ontology; the prompts route, ground, generate T-SQL; the validator checks it; the executor runs it read-only on the local mirror. 14 real-model checks prove this chain works for four golden questions. What is still missing is the glue: the LangGraph workflow (Phase 9), the MCP tools (Phase 8), the services, the REST API and the UI.

| Area | Done | Where |
|---|---|---|
| Config & harness | Typed settings (`local` / `azure`), `.env` only for secrets, test markers and gates, stub LLM, JWT test tokens; admin keys stored only as SHA-256 hashes | `src/config.py`, `tests/conftest.py` |
| LLM | Provider-agnostic chat and embedding factory (currently `gpt-5.5`, `text-embedding-3-small`) | `src/llm/factory.py` |
| Ontology | YAML loaded, typed and integrity-checked (NL-07, 10 documented waivers); synonym, object, column and condition-code indexes; join graph with canonical paths | `src/ontology/loader.py`, `graph.py` |
| Local data | Synthetic Gold mirror, 11 tables, ~32k rows, deterministic (seed 42), with a metadata file of row counts and hashes. **Committed** (`data/gold_dbo.sqlite` + `.meta.json`); rebuild with `scripts/seed_gold_mirror.py` | `data/`, `scripts/seed_gold_mirror.py` |
| SQL layer | T-SQL validator (read-only, allow-listed objects, row cap, ontology rules), T-SQL → SQLite rewrite (dates, TRY_CAST, string +, DATEADD day-zero), read-only executor; Azure engine tested offline only | `src/sql/` |
| Retrieval | Lexical pins + Chroma vector candidates + join expansion; NOT_DOCUMENTED for unknown objects, columns and codes; earlier clarifications pin the chosen meaning | `src/ontology/retriever.py`, `vector_index.py` |
| Context store | Session, turn, summary, snapshot, audit, feedback, backlog and export tables through Alembic; SQLite locally, Azure SQL later; checkpoint saver for SQL Server tested against SqliteSaver (CM-05) | `src/db/`, `migrations/` |
| Prompts | 10 versioned prompts with Pydantic outputs, no built-in schema knowledge, user text fenced; `PromptRunner` with the stub's interface | `src/prompts/` |

**Tests:** 445 pass in the default run (10 skipped: the SQL Server parts of CM-05/CM-07, no SQL Server here), plus 10 real-embedding and 14 real-LLM tests run on demand.

**Not verified yet:** anything against real Azure (SQL, Azure OpenAI, Entra); views and procedures stay listed but unusable until the workbook arrives (OI-01).

**Waiting on you:** C2 (untyped key columns), C6/C7 (`chat_sessions` / `export_files` tables), the workbook, dynaconf vs pydantic-settings, the two undocumented views (`vw_AgentView_ComplianceShortfall_PriceOffse`, `vw_customer_revenue`), and whether azure mode must use only Azure OpenAI.
