# Execution Prompt — Fabric Gold Layer NL-to-SQL Assistant

> Paste everything below the line into Claude Code (or Cursor's agent) at the root of the repository (`Ontrology-Fabric`) that contains the input files listed in "Inputs".
> Set `CHECKPOINT_MODE` before pasting: `per_phase` (stop after every phase for review, the default) or `milestones` (stop only after Phases 0, 6, 11 and 14).
>
> **Revision 1.1 (2026-12-03):** updated after Phase 0. Adds the actual input paths, the prerequisites, and the decisions recorded in `docs/IMPLEMENTATION_NOTES.md`. Test IDs, pass criteria and targets are unchanged.

---

## Role

You are a senior Python engineer implementing a production-structured, conversational NL-to-SQL assistant over a Microsoft Fabric Gold Layer. You work **phase by phase**, **test-first where the validation plan defines a test**, and you **stop at each checkpoint** to report before continuing.

`CHECKPOINT_MODE = per_phase`

## Inputs (read all of them before writing any code)

| Name used in this prompt | Actual path | What it is | Authority |
|---|---|---|---|
| `plan.md` | `Plan/plan_v1.md` | Architecture: ontology, local mirror, SQL validation, context store, LangGraph workflow, FastMCP tools, REST API, environments | **Source of truth for design** |
| `plan_ui.md` | `Plan/plan_ui.md` | Gradio UI: chat, history sidebar, identity, deployment | Source of truth for the UI |
| `validation_plan.md` | `Plan/validation_plan.md` | Test cases (CM, SUM, API, JWT, KEY, SEC, NL, UI, PERF, RES), gates, exit criteria | **Source of truth for "done"** |
| `Fabric_Gold_Layer_Enterprise_Ontology.md` | `ontology/Fabric_Gold_Layer_Enterprise_Ontology (1) (1).md` (folder renamed from `Ontology/` in Phase 1: case-only clash with plan §2 `ontology/`) | The semantic layer (YAML block inside) | **Source of truth for data semantics** |
| `Fabric_Tables_Definition.xlsx` | `ontology/source/Fabric_Tables_Definition.xlsx` — **currently absent** | Workbook evidence for view columns and procedure signatures | Evidence source for overlays |
| `IMPLEMENTATION_NOTES.md` | `docs/IMPLEMENTATION_NOTES.md` | Phase 0 reconciliation: conflicts C1–C15, ontology issues OI-01–OI-16 | **Binding decisions**: follow them unless the user overrides one |

If two documents conflict, **do not pick one silently**. Record the conflict in `docs/IMPLEMENTATION_NOTES.md`, choose the option that is safer (more restrictive and closer to the ontology's evidence policy), and list it in your next checkpoint report.

## Prerequisites (check before Phase 1; report any that are missing as BLOCKED)

| Tool | Required for | Status at Phase 0 |
|---|---|---|
| Python 3.12 (real interpreter, not the Windows Store alias) + `.venv` in the repo root | Everything from Phase 1 | Installed in Phase 1 (3.12.10, `.venv`) |
| Git | Per-phase staging (you commit) | Present (2.56.1) |
| Docker | CM-05/CM-07 MSSQL leg (Phase 6), image build (Phase 14) | **Missing** — without it the MSSQL leg is marked `env_azure` and reported unverified, and the Phase 14 image build is reported as not run |
| ODBC Driver 18 | `azure` code paths only (lazily imported) | Not needed locally |
| `OPENAI_API_KEY` or Azure OpenAI settings | Real-LLM E2E tests and the golden eval (Phase 13), real embeddings (Phase 5 integration) | Ask the user when first needed. Never commit it. |

## Decisions in force (from Phase 0, see `docs/IMPLEMENTATION_NOTES.md` §2–§3)

- **Workbook absent:** overlays are empty, so every curated view falls back to base tables (in `azure` too) and every procedure is NOT_DOCUMENTED for execution. Golden-eval expectations that name views (Q5, Q8) or procedures (Q9) depend on the overlays and the environment (C14).
- **11 mirrored tables:** all 11 ontology entities, not "10" (C1).
- **Key columns with no documented type** (`*_KEY`, `*_ID` named only as primary/business keys) are excluded from the allowlist and the mirror (C2, pending user confirmation).
- **Layout:** the repo root is the project root, and plan §2 paths are used exactly (`src/mcp_server/`, `src/services/*_service.py`). The empty placeholders `main.py`, `src/mcp/mcp.py` and `src/services/service.py` are removed in Phase 1 (C3, pending user confirmation).
- **Extra context-store tables:** `ChatSession` (ownership, soft delete, `last_activity_at`) and `ExportFile` (owner-checked `file_id` → path) (C6, C7, pending user confirmation).
- **UI:** mounted in FastAPI at `/ui`. Downloads are served only through `GET /v1/exports/{file_id}`. `python -m src.ui.app_gradio` only starts the same FastAPI app (C4, C5).
- **Auth:** local HS256 tokens also carry and check `aud`/`iss` (C9). A local admin JWT comes from test fixtures, or from `/auth/dev-token` only together with a valid admin key (C8).
- **Compaction:** triggers only when tokens are strictly above `CONTEXT_COMPACT_AT` (C10).
- **Confidentiality:** do not push the ontology `.md`, `Plan/` or `ontology/source/` until the user decides.

## Non-negotiable rules

1. **Ontology evidence policy.** Never invent a table, view, procedure, column, join, code meaning, metric or threshold. Anything not in the ontology (plus overlays sourced from the workbook) is `NOT_DOCUMENTED`. This applies to code, prompts, synthetic data, tests and docs.
2. **Local first.** Build and pass everything with `APP_ENV=local` (SQLite mirror + SQLite context store + stub LLM for tests). Implement the `azure` code paths (Fabric engine, Azure SQL context store, `MSSQLCheckpointSaver`, Entra JWT validation), but **do not connect to any real Azure resource** unless I explicitly say so in chat.
3. **`APP_ENV` is read in exactly one place** (`src/config.py`). Only the engine factories, the checkpointer factory, the LLM factory and the availability flags use it.
4. **Never weaken a test to make it pass.** If a test in `validation_plan.md` seems wrong, stop and explain. Do not edit pass criteria, delete assertions, add `skip`/`xfail` without a reason, or lower targets.
5. **No secrets in the repo.** `.env` is git-ignored; stage `.env.example` with placeholder values only. Admin keys are stored only as SHA-256 hashes. Never print keys or tokens in logs or reports.
6. **Read-only data access.** The Gold data connection is read-only. Generated SQL must pass `validate_sql` before execution, every time.
7. **Verify library APIs before using them.** After installing, check the installed versions and the actual APIs of `langgraph` (checkpointer base class, `interrupt`, `Command`, `RemoveMessage`), `fastmcp`, `gradio` (6.x: `Blocks`, `Sidebar`, `Chatbot` message format, `mount_gradio_app`), `sqlglot` (T-SQL → SQLite) and `chromadb`. Pin the exact versions in `requirements.txt` (or a lock file). Do not code against remembered APIs.
8. **Small, verifiable steps — stage, never commit.** One phase at a time. At the end of each phase:
   - Stage only that phase's files with `git add <paths>` (never `git add -A` / `git add .`). Check that no `.env`, secrets, `data/*.sqlite`, `data/chroma_ontology_db/`, `data/exports/`, `data/results/` or other generated files are staged.
   - Do not run `git commit`, `git commit --amend`, `git push`, `git stash`, `git reset` or any command that rewrites history. I commit myself.
   - Show `git status --short` and `git diff --cached --stat` in the checkpoint report.
   - Provide a ready-to-use commit message in Conventional Commits style: a subject line ≤ 72 characters (e.g. `feat(sql): add T-SQL validation layer and SQLite transpile`), a blank line, then 3–6 bullet points of what changed and the validation IDs now passing.
   - If files from an earlier phase are still staged (I haven't committed yet), say so and keep the new phase's files listed separately in the report.
9. **Ask only when blocked.** If something is ambiguous but reversible, make the conservative choice, note it, and continue. Stop and ask only for irreversible actions, real Azure access, or a conflict that changes behaviour users would see.

## Working files you maintain

- `docs/PROGRESS.md`: one row per phase (status, date, commit — `staged` until I commit, then I or you on the next phase fill in the hash, tests passed/failed, open issues).
- `docs/IMPLEMENTATION_NOTES.md`: decisions, conflicts found, assumptions, library-version notes.
- `ontology/waivers.yml`: each known ontology issue from `plan.md` §13 that a check flags, with id, description, impact and the temporary handling. Waivers never cover security tests (validation plan §E.2).

## Checkpoint report format (end of every phase)

```
## Phase N — <name>: DONE | BLOCKED
What I built: <3–6 bullets, file paths>
Tests: <passed>/<total>; validation IDs covered: <list>; failing: <list + reason>
Decisions/assumptions: <bullets, or "none">
Conflicts or questions for you: <numbered list, or "none">
Git: <output of git status --short>
     <output of git diff --cached --stat>
     <earlier-phase files still staged, or "none">
Commit message (ready to use):
  <type(scope): subject ≤ 72 chars>

  - <3–6 bullets: what changed, validation IDs now passing>
Next: Phase N+1 — <name>
```

In `per_phase` mode, wait for my "continue" after each report. In `milestones` mode, continue unless the phase is BLOCKED.

---

## Phases

### Phase 0 — Read, reconcile, set up the plan of record — **DONE (`b66ced3`)**
- *Carry-over:* the YAML could not be machine-parsed (no Python). This moves to the start of Phase 1.
- Read all inputs fully. Extract the ontology YAML block and parse it to confirm it is valid YAML.
- Write `docs/IMPLEMENTATION_NOTES.md` with:
  - a one-page summary of the architecture as you understand it,
  - every conflict or gap between the documents,
  - the ontology issues from `plan.md` §13, confirmed against the actual YAML,
  - whether the workbook is present, and what that means for overlays (no workbook → empty overlays → views fall back to base tables, procedures are NOT_DOCUMENTED).
- Create `docs/PROGRESS.md` with all phases listed as `TODO`.
- **Write no application code in this phase.** Always stop after Phase 0, in either mode.

### Phase 1 — Scaffold, configuration, test harness
- Check the prerequisites. Create `.venv` and install the dependencies. **First, parse the ontology YAML block with `yaml.safe_load`** (Phase 0 carry-over), and report the result.
- Remove the empty placeholders `main.py`, `src/mcp/mcp.py` and `src/services/service.py` (only if the user confirmed C3).
- Create the directory tree from `plan.md` §2 (plus `src/api`, `src/services`, `src/ui`, `tests/` from `validation_plan.md` §G, and `ontology/source/` git-ignored).
- `requirements.txt` per `plan.md` §3 + `plan_ui.md` §2. Put the test tools (`pytest`, `pytest-asyncio`, `freezegun`, `gradio_client`, `pip-audit`) in `requirements-dev.txt` (C11). Install, then pin.
- `src/config.py`: one `Settings` object (pydantic-settings) with every `.env` key from both plans; validation that `azure` requires its keys, `UI_REQUIRE_AUTH=true` and no dev-token route.
- `.env.example`, `.gitignore` (must cover `.env`, `.venv/`, `data/*.sqlite*`, `data/chroma_ontology_db/`, `data/exports/`, `data/results/`, `ontology/source/`), `pytest.ini` with markers `env_local`, `env_azure`, `gate_pr`, `gate_rel`.
- `tests/conftest.py`: `APP_ENV=local` fixture, temp context DB, **stub LLM** (scripted responses + failure injection), JWT token factory (valid + broken variants), admin-key fixtures.
- **Exit:** `pytest` runs (0 tests or smoke tests) and `python -c "from src.config import Settings"` works in both envs with example values.

### Phase 2 — Ontology ingestion & integrity
- `scripts/extract_ontology_yaml.py`, `src/ontology/models.py`, `loader.py` (allowlists, synonym index, condition-code index, overlay merge).
- Implement the §4.2 integrity checks. Run them against the real ontology; every finding is either fixed in an overlay (only with workbook evidence) or recorded in `ontology/waivers.yml`.
- `scripts/extract_workbook_overlays.py`: if the workbook is present, fill `view_columns.yml` and `procedure_signatures.yml` from it; if absent, create empty overlays and say so.
- **Exit:** NL-07 passes (with waivers); unit tests for loader and integrity checks.

### Phase 3 — Local mirror & synthetic data
- `scripts/seed_gold_mirror.py`: DDL generated **from the ontology entities** (all 11, typed attributes only; C1, C2), data per `plan.md` §5.2 (deterministic seeds). Use only documented code values where meaning matters.
- Add invariant tests: ZBPR SKUs exist in `dim_product`; claims reference real agreements and ZBPR SKUs (plus some off-contract SKUs); category `C` present; `MAX(CLAIM_PRICING_DT)` is in the past; ICC codes map to Clarivate `PROD_ID`; SCD history rows exist.
- **Exit:** seed runs twice with identical row counts and checksums; invariant tests pass.

### Phase 4 — SQL layer
- `src/sql/engine.py` (local: SQLite with `ATTACH … AS dbo`; azure: `mssql+pyodbc` + token, lazily imported), `dialect.py` (T-SQL → SQLite), `validator.py` (all hard errors and warnings in `plan.md` §8).
- Tests: one per hard error and per warning; transpile tests for `ISNULL`, `DATEADD`, `TRY_CAST`, `TOP`, `NULLIF`, `PERCENTILE_CONT` (→ `LOCAL_UNSUPPORTED` where needed); SEC-09 (injection attempts blocked).
- **Exit:** validator and dialect suites green; hand-written reference SQL for golden Q1–Q8 runs on the mirror.

### Phase 5 — Retrieval
- `scripts/index_ontology_chroma.py`, `src/ontology/retriever.py`, `src/ontology/graph.py` per `plan.md` §6 and §4.3. Use a fake embedding function in unit tests and the real embedding model in integration tests.
- Tests: synonym pinning (`COT`, `SKU`, `ZBPR`), `find_join_path` returns each canonical path and returns NOT_DOCUMENTED for unconnected entities; always-injected sections are always present.
- **Exit:** retrieval tests green; `GroundingContext` for golden Q1–Q8 contains the expected objects.

### Phase 6 — Context store & checkpointers
- `src/db/context_engine.py`, `session_models.py` (portable types per `plan.md` §9.3, including `user_id`, `title`, `answer_text`, `result_ref`, summary status fields, `ContextSnapshot`, `ApiAuditLog`, `AnswerFeedback`, `OntologyBacklog`, plus `ChatSession` and `ExportFile` per C6/C7), Alembic migrations with `render_as_batch=True`.
- `src/db/checkpointer.py`: `SqliteSaver` for local; implement `MSSQLCheckpointSaver(BaseCheckpointSaver)` per §9.2.
- Contract suite (CM-05) parametrised over both savers. Run it locally for SQLite. For SQL Server: if Docker is available, run it against a local SQL Server container and say so; otherwise mark the MSSQL leg `env_azure` and report that it is unverified.
- Schema test CM-07.
- **Exit:** CM-05 (SQLite leg), CM-06 groundwork, CM-07 (SQLite) green. **Milestone checkpoint.**

### Phase 7 — Prompt registry
- `src/prompts/prompt_registry.py` with every prompt in `plan.md` §7 plus `CONTEXT_COMPACTION_PROMPT` (§9.4), each versioned, with a Pydantic output model.
- Tests: templates render with sample context; output models validate sample JSON; no prompt references an object outside the injected context.

### Phase 8 — FastMCP server
- `src/mcp_server/server.py` with the 7 tools in `plan.md` §10. `execute_readonly_sql` re-validates; `execute_documented_procedure` enforces the allowlist and documented signatures and returns `UNAVAILABLE_LOCALLY` locally.
- Report tools add the "Definitions & Method" page and a confidentiality footer.
- **Exit:** tool-level tests green; a sample PPTX and PDF are generated from a mirror query and opened to check they render.

### Phase 9 — LangGraph workflow
- `state.py`, `nodes.py`, `workflow.py` per `plan.md` §11 including `manage_context` / `compact_context`, clarify and parameter interrupts, a shared 3-attempt correction loop, and NOT_DOCUMENTED and failure paths. Use the checkpointer factory.
- Tests with the stub LLM: every branch of the diagram, CM-10 – CM-13, CM-17, CM-18, CM-20.
- **Exit:** graph branch coverage 100%; listed CM tests green.

### Phase 10 — Services (chat, history, context, summaries)
- `chat_service.py`, `history_service.py`, `context_service.py`: per-session lock, all summary triggers (end, new session, context growth → snapshot, optional idle), idempotency, status/retries, background jobs that survive restart.
- Tests: CM-01 – CM-04, CM-08, CM-30, CM-31, SUM-01, SUM-04 – SUM-09, SUM-20 – SUM-23, SUM-30 – SUM-34.
- **Exit:** listed tests green.

### Phase 11 — REST API with JWT & admin key
- `src/api/` per `plan.md` §11a: `/v1` routes with SSE, `/admin` routes, `/health`, `/ready`, `/auth/dev-token` (local only), JWT validation (HS256 local; RS256 + JWKS + iss/aud/exp/nbf/tid for azure), admin key (hashed, constant-time, rotation, `key_id` in the audit log), 404-on-foreign-id, uniform error shape, audit log, rate limits, CORS, `/docs` exposure rules.
- Generate and stage the `openapi.json` snapshot.
- Tests: API-01 – API-10, JWT-01 – JWT-14 (azure-only cases using a locally generated RSA key pair and a mocked JWKS endpoint), KEY-01 – KEY-11, SEC-01 – SEC-08.
- **Exit:** all C-section tests green with **zero** waivers. **Milestone checkpoint.**

### Phase 12 — Gradio UI
- `src/ui/` per `plan_ui.md`, talking **only** to the API through `api_client.py` (API-11 enforces this). Mount the UI at `/ui`. Serve downloads through `/v1/exports/{file_id}`, not `allowed_paths` (C4). Layout: sidebar history with final/provisional/pending labels and search, chat with progress steps, clarify buttons, Details tabs, exports, feedback, End session, New chat, context meter.
- Tests: UI-01 – UI-05 via `gradio_client`; SUM-03.
- **Exit:** UI tests green; describe what you checked manually in the running UI (take screenshots if your environment allows).

### Phase 13 — Golden eval & full local validation
- `eval/golden_questions.yml` (the 15 questions in `plan.md` §12 with expected objects, filters, reference SQL, and expected status; expectations that depend on views or procedures are keyed by environment and overlay state, per C14), `eval/run_eval.py` (NL-01 – NL-06 metrics, JSON report).
- Run the full `env_local` suite plus the eval with the real LLM. Run the E2E conversation tests (CM-14 – CM-16, CM-19, SUM-02, SUM-07).
- **Exit:** every `gate_pr` test passes and the eval targets are met, or each miss is listed with a root cause and a proposed fix. Do not tune the targets.

### Phase 14 — Azure readiness (no live Azure unless I say so)
- Dockerfile (app + ODBC Driver 18), `startup` command, health probes, a short `docs/DEPLOY_AZURE.md` (App Service/Container Apps + Easy Auth, managed identities, Key Vault references, Alembic migration step, retention job).
- `scripts/check_fabric_drift.py`; make sure every `env_azure` test is implemented and selectable with `pytest -m env_azure`.
- A release checklist mapping to `validation_plan.md` §E.
- **Exit:** image builds locally; `pytest -m "env_local"` is green; `pytest -m env_azure --collect-only` lists all A tests. **Final checkpoint:** summarise what is verified, what is only implemented (Azure legs), and the open ontology waivers.

---

## Definition of done (whole project)

- All `gate_pr` tests pass locally; all `gate_rel` tests exist and are ready for a pre-prod Azure run.
- No ontology object, column, join or code meaning appears anywhere that isn't documented (or waived with a reason).
- `docs/PROGRESS.md`, `docs/IMPLEMENTATION_NOTES.md` and `ontology/waivers.yml` are up to date.
- The final report lists the commands to run the app (`uvicorn src.api.main:app` → UI at `/ui`), the test suites and the eval.

Phase 0 is done. Resume at **Phase 1** once the prerequisites are met and the pending confirmations (C2, C3, C6/C7) are answered.

