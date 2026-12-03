# Implementation Notes

Plan of record for the Fabric Gold Layer NL-to-SQL Assistant. Written in Phase 0; updated at every phase.

## 0. Inputs found

| Expected (execution prompt) | Actual path in repo | Status |
|---|---|---|
| `plan.md` | `Plan/plan_v1.md` (titled "plan-NL-SQL.md", Revision 2.0) | Present, renamed |
| `plan_ui.md` | `Plan/plan_ui.md` | Present |
| `validation_plan.md` | `Plan/validation_plan.md` | Present |
| `Fabric_Gold_Layer_Enterprise_Ontology.md` | `ontology/Fabric_Gold_Layer_Enterprise_Ontology (1) (1).md` (folder renamed from `Ontology/` in Phase 1, C16) | Present, odd filename |
| `Fabric_Tables_Definition.xlsx` | — | **Absent** |
| Execution prompt | `Plan/execution_prompt.md` | Present |

Throughout these notes, "plan" means `Plan/plan_v1.md`, cited by its section numbers.

**Workbook absent → consequences (per plan §12 step 3 and execution prompt Phase 2):**
- `ontology/overlays/view_columns.yml` and `procedure_signatures.yml` will be created **empty**.
- No curated view has a documented column list, so the validator must reject every view-column reference, and `plan_strategy` always falls back to base tables + canonical join paths.
- No procedure has an overlay signature. The ontology itself documents only the inputs/outputs of `usp_CPQ_Prompt_MarginAccretive`, inside a `natural_language_examples` entry (not as a formal signature). Conservative decision: **all procedures are NOT_DOCUMENTED for execution** until a signature lands in `procedure_signatures.yml`. In `local` they return `UNAVAILABLE_LOCALLY` regardless.
- Overlays may only be filled from workbook evidence. Nothing is filled by hand.

**Environment found on this machine (2026-12-03):**
- Git 2.56.1. **No Docker.** No Node. Python was missing in Phase 0. **Phase 1 installed Python 3.12.10** (winget, user scope) and created `.venv`.
- Consequences: the CM-05 MSSQL leg (Phase 6) will be marked `env_azure`/unverified unless Docker becomes available.
- **YAML parse (Phase 1, `yaml.safe_load`): valid.** One fenced block; 16 top-level keys; 11 entities, 8 condition types, 12 relationships, 4 canonical join paths, 23 metrics, 37 curated views, 10 procedures, 14 semantic rules, 5 examples, 5 documented gaps. Confirms C1 (11 tables), OI-01 (undocumented example view) and OI-09 (`join_conditions` list), and **corrects OI-04** (see §3).

---

## 1. Architecture summary (as understood)

A conversational assistant that turns business questions into **grounded, validated, read-only T-SQL** over a Microsoft Fabric Gold Layer. It answers with results plus a grounding trace, and it refuses (`NOT_DOCUMENTED`) anything the ontology does not document.

**One switch, two environments.** `APP_ENV` is read only in `src/config.py`. Only the factories (Gold engine, context engine, checkpointer, LLM) and availability flags consume it.

| | `local` | `azure` |
|---|---|---|
| Gold data | `data/gold_dbo.sqlite`, `ATTACH … AS dbo`, synthetic data generated from ontology entities | Fabric SQL endpoint, `mssql+pyodbc`, Entra ID, read-only principal |
| SQL | T-SQL generated → `sqlglot` transpile to SQLite | T-SQL as generated |
| Views / procs | Only views in `local_mirror.yml`; procs `UNAVAILABLE_LOCALLY` | All documented views; allowlisted procs with documented signatures |
| Context store | `data/context_store.sqlite` + `SqliteSaver` | Azure SQL DB + custom `MSSQLCheckpointSaver` |
| Auth | HS256 dev JWT (`/auth/dev-token`, local only) | Entra ID RS256 via JWKS |

**Pipeline per turn (LangGraph, thread = session):**
`manage_context` (tiktoken budget → `compact_context` + `ContextSnapshot`) → `intent_router` → `ground_question` (synonym pinning + typed Chroma retrieval + join-path expansion + always-injected rules) → clarify interrupt | NOT_DOCUMENTED | `plan_strategy` → `generate_sql` → `validate_sql` (sqlglot AST: read-only, object/column allowlists, semantic lints) → `execute_sql` → shared 3-attempt correction loop → answer + grounding trace → `log_turn`. Side branches: `procedure_call`, `export_ppt/pdf`, `end_session` → summary + ontology backlog.

**Layers (bottom-up):** ontology loader + integrity checks → local mirror → SQL engine/dialect/validator → retrieval (Chroma + relationship graph) → context store (SQLAlchemy + Alembic, portable SQLite/SQL Server) + checkpointer → prompt registry (versioned, structured output) → FastMCP tools (7) → LangGraph workflow → services (chat/history/context; locks, summary triggers, idempotent jobs) → FastAPI (`/v1` JWT, `/admin` key + Admin role, SSE, audit log, rate limits) → Gradio UI mounted at `/ui`, talking only to the API.

**Definition of done:** the `validation_plan.md` test IDs (CM, SUM, API, JWT, KEY, SEC, NL, UI, PERF, RES) with their gates. The C-section security tests have zero waivers.

---

## 2. Conflicts and gaps between documents

Each item gives the conflict, the conservative choice taken, and whether you need to decide.

| # | Conflict / gap | Sources | Decision (conservative) | Needs you? |
|---|---|---|---|---|
| C1 | Plan says "the **10** documented base tables", but lists 11 names, and the ontology has **11 entities** (incl. `dim_agreement_exception`). | plan §1, §5.1; ontology `entities` | The ontology is the source of truth for data semantics: **mirror all 11 entity tables**. | No |
| C2 | Primary/business key columns (`CUSTOMER_KEY`, `PRODUCT_KEY`, `MEMBERSHIP_KEY`, `MEMBERSHIP_ID`, `AGREEMENT_PARTNER_KEY`, `AGREEMENT_PARTNER_ID`, `PRODUCT_COST_KEY`, `PROD_COST_ID`, `PRICE_LIST_KEY`, `PRICE_LIST_ID`, `AGREEMENT_ITEM_KEY`, `CLAIMS_KEY`, `CLARIVATE_USDRG_ID`) are named as keys but are **not in `attributes`**, so they have no datatype. Only `AGREEMENT_KEY` is a typed attribute. | ontology `entities` | Not in `column_allowlist`, and not created in the mirror (creating them would invent a datatype). Record a waiver. Revisit when the workbook arrives. | Confirm |
| C3 | Directory layout: plan §2 uses root `nl-to-sql-fabric/` and `src/mcp_server/`, `src/app.py`. The repo already has empty placeholders `main.py`, `src/mcp/mcp.py`, `src/services/service.py`. | plan §2; repo | Use the **repo root** as the project root and follow plan §2 exactly (`src/mcp_server/server.py`, `src/services/*_service.py`). **Remove the three empty placeholder files** in Phase 1. | Confirm deletion |
| C4 | UI launch: plan_ui §3/§10 says `python -m src.ui.app_gradio` and `launch(allowed_paths=…)`; plan §11a and the execution prompt say Gradio is **mounted in FastAPI at `/ui`**. | plan_ui §3, §5.3, §10; plan §11a | **Mount at `/ui`** (`uvicorn src.api.main:app`). Downloads are served only through `GET /v1/exports/{file_id}` (owner-checked), not `allowed_paths`. `python -m src.ui.app_gradio` becomes a thin wrapper that starts the same FastAPI app. `UI_HOST`/`UI_PORT` configure that server. | No |
| C5 | plan_ui §5.1/§11 describes the services wrapping the graph and the UI calling `chat_service` directly, but plan_ui §3 and API-11 forbid the UI importing anything except the API client. | plan_ui §3, §5.1; validation API-11 | **UI → `api_client.py` → REST only.** `chat_service` sits behind the API. | No |
| C6 | **No session table.** `POST /v1/sessions` creates sessions with no turns yet, soft-delete needs a flag, and history needs `last_activity_at` (plan §9.3 even says `SessionSummary.user_id` is "indexed with `last_activity_at`", but no such column is listed). §9.3 has only per-turn `ChatSessionLog` and per-session `SessionSummary`. | plan §9.3, §11a; plan_ui §6.1, §8 | Add a **`ChatSession`** table: `session_id` (PK, String(64)), `user_id` (String(128)), `title`, `created_at`, `last_activity_at`, `deleted_at` (nullable), index `(user_id, last_activity_at)`. It is the ownership source of truth for every `{id}` check. | Confirm |
| C7 | **No export-file table.** `GET /v1/exports/{file_id}` needs an owner-checked id → path mapping. | plan §11a; validation API-06, SEC-08 | Add **`ExportFile`**: `file_id` (UUID), `user_id`, `session_id`, `request_ids` (JSON), `format`, `rel_path`, `created_at`. The path is never taken from the client. | Confirm |
| C8 | Admin JWT in `local`: admin routes need a JWT with the `Admin` role, but the only local token source is `/auth/dev-token`. | plan §11a; validation KEY-* | In local, `/auth/dev-token` may issue `roles: ["Admin"]` only when explicitly requested **and** the request also carries a valid admin key. Test fixtures sign tokens directly. | Confirm |
| C9 | `aud` validation (JWT-07) is required in `L` as well, but plan §11a describes `aud` only for Entra tokens. | validation JWT-07; plan §11a | Local HS256 tokens also carry and require `aud = API_AUDIENCE` and `iss` = a fixed local issuer. | No |
| C10 | Compaction threshold wording: "no compaction at 1,499; compaction at the first turn **above** 1,500". The plan says "`> CONTEXT_COMPACT_AT`". | validation CM-11; plan §9.4 | Strict `>`: exactly 1,500 tokens does **not** compact. | No |
| C11 | Test tooling: `pytest-asyncio`, `freezegun`, `gradio_client`, `pip-audit` are required by the validation plan but missing from plan §3. | validation §1, SEC-11 | Add them as dev dependencies. | No |
| C12 | Local LLM default `LLM_PROVIDER=openai` (plan §1.1) versus the rule that embeddings must be the same model in both envs. | plan §1.1 | Allowed: same model name `text-embedding-3-small` on either provider. The Chroma index records provider + model in collection metadata, and the retriever refuses to query on a mismatch. | No |
| C13 | The `azure` UI identity reads the Easy Auth token store, while plan §11a requires an access token for the **API audience**. | plan_ui §7; plan §11a | Implement as specified (forward the Easy Auth access token for the API audience). Not verifiable locally; marked `env_azure`. | No |
| C14 | Golden Q5/Q8 expect curated views in `azure` but base-table fallbacks in `local`. With **no workbook**, views have no documented columns, so even `azure` must fall back to base tables. | plan §12; C-workbook | `azure` also uses base tables until `view_columns.yml` is filled. The eval's expected objects become env- and overlay-dependent. NL-08 parity will hold trivially for now. | Note |
| C16 | Input folder `Ontology/` vs plan §2 `ontology/`: a case-only clash (one folder on Windows, two on Linux). | repo; plan §2 | Renamed to `ontology/` in Phase 1 (D1-1). | No |
| C15 | Golden Q5 local fallback ("ZBIP list vs realized ASP") and Q8 ("header `AGREEMENT_VALID_TO_DT` + IS_CURRENT") use the documented metrics `discount_percent_vs_list` and the `Agreement` attributes. Both are documented, so no conflict. "Next quarter" is computed from `GETDATE()`, the same semantics as the view's purpose text. | plan §12; ontology | OK as written. | No |

---

## 3. Ontology issues (plan §13) confirmed against the actual YAML

| §13 # | Issue | Confirmed? | Evidence in YAML | Handling |
|---|---|---|---|---|
| 1 | Example uses undocumented view `vw_customer_type_price_consistency_agent` | **Yes** | `natural_language_examples[3].mapping.preferred_view`; not in any `curated_views` group | Waiver `OI-01`. The loader drops the example from retrieval and the eval. It stays in the YAML untouched. |
| 2 | View columns undocumented | **Yes** | `curated_views` entries have only `view` + `purpose`. Columns such as `PRODUCT_FAMILY_NAME`, `ACCOUNT_FAMILY_SHARE_PCT`, `PEER_AVG_SHARE_PCT`, `SHARE_GAP_VS_PEERS`, `PENETRATION_FLAG`, `OPPORTUNITY_REVENUE_USD` appear only in example 3. | Waiver `OI-02`. Empty overlay, so view columns are blocked. |
| 3 | Procedure signatures undocumented | **Yes** | `stored_procedures` entries are `procedure` + `purpose` only. MarginAccretive inputs/outputs appear only in example 5. | Waiver `OI-03`. All procedures are NOT_DOCUMENTED for execution (see §0). |
| 4 | Case-only collision / truncation | **Partly. Corrected in Phase 1 by machine parse.** | `dbo.vw_AgentView_ComplianceShortfall_ByProduct` vs `dbo.vw_agentview_compliance_shortfall_byproduct` differ by **case and underscores**, so they do **not** collide in SQLite (the lowercase comparison finds 0 collisions across the 37 views). They are near-duplicate names, still confusing for an LLM. `dbo.vw_AgentView_ComplianceShortfall_PriceOffse` (also referenced by metric `agreement_compliance_percent`) still looks truncated. | Waiver `OI-04` (near-duplicate + truncation, not a collision). Both kept case-preserved in the allowlist. Integrity check #4 stays in place. Neither is mirrored. |
| 5 | Non-executable metric filter | **Yes** | `metrics.last_12_months_revenue.filter` contains `MAX(CLAIM_PRICING_DT)` in a row filter | Waiver `OI-05`. The prompt and reference SQL use an anchor CTE. The validator's "aggregate in WHERE" hard error catches a literal copy. |
| 6 | Key type inconsistencies | **Yes** | `AGREEMENT_NUM` bigint (exception) vs varchar(10). `PROD_NUM` varchar(180) product / (50) cost / (18) price list; `AGREEMENT_PROD_NUM` & `CLAIM_PROD_NUM` varchar(18). `PROD_STANDARD_PRICE`, `PROD_MOVING_AVG_PRICE` varchar(50). Also `CLAIM_ORIGINAL_AGREEMENT` varchar(30). | Waiver `OI-06`. The validator warns on mismatched key joins. No normalization is invented. |
| 7 | Product has no `default_filter` | **Yes, partly mitigated** | `Product` has `IS_CURRENT` but no `default_filter`. **However**, canonical path `customer_product_sales` documents `Product.IS_CURRENT = 'Y'`, and rule `CURRENT_DIMENSION_ROWS` names product explicitly. | Waiver `OI-07`: apply `IS_CURRENT='Y'` on Product via the documented rule/path. The ontology itself is not edited. |
| 8 | Undocumented code meanings | **Yes** | No value lists for `CLAIM_POSTING_STATUS` (only `'2'` used in rules), `AGREEMENT_RELEASE_STATUS`, `AGREEMENT_PARTNER_FUNCTION`, `MEM_TYPE`, `MEM_TIER` | Expected behaviour (NOT_DOCUMENTED). Listed for traceability; synthetic data uses opaque codes. |

**Additional structural findings (relevant to the loader and integrity checks):**

| ID | Finding | Handling |
|---|---|---|
| OI-09 | `membership_references_customer` uses `join_conditions` (a **list**) instead of `join_condition`, and its second item carries prose ("… for trade-organization enrichment"). | Model accepts both forms. The parser strips the documented trailing qualifier into an `annotation` field; both edges are kept. |
| OI-10 | `claim_references_product.optional_sales_org_condition` is conditional prose ("when documented by the selected view"). | Stored as an optional, non-default edge condition. Never applied automatically, because no view columns are documented. |
| OI-11 | `canonical_join_paths` use `Entity.COLUMN` notation and embed filters as path steps (`AgreementItem.CONDITION_TYPE = 'ZBGP'`). `agreement_product_actuals` uses a separate `agreement_item_filter` key. Relationships use `dbo.table.COLUMN`. | The loader normalizes all three notations to `(entity, column)` and separates equality joins from literal filters. |
| OI-12 | Metric `agreement_compliance_percent` uses `curated_views:` (a list) where other metrics use `preferred_view:`; `target_price` etc. use `source_procedure:`. | The model supports all three keys. Integrity check #2 covers all of them. |
| OI-13 | `AgreementException.primary_key: NOT_DOCUMENTED` and a list-valued `business_key`; `MarketBenchmark` has no `business_key`. | Model allows `NOT_DOCUMENTED` / list / absent. |
| OI-14 | `ml_pricing.*` views live in a second schema; the local mirror attaches only `dbo`. | Allowlist is schema-qualified. `ml_pricing` views are not available locally (no columns either). |
| OI-15 | `dbo.VW_CLAIMS_12_MONTHS` is the only upper-case view name. | Case preserved; no collision. |
| OI-16 | Example 1 (`"agreement price for each product"`) has no `group_by` / agreement filter; golden Q1 adds `agreement 0000012345`. | No conflict; the agreement filter is a user-supplied literal. |

All of OI-01…OI-07 and OI-09…OI-14 go into `ontology/waivers.yml` in Phase 2, if the integrity checks flag them. Per validation §E.2, no waiver can cover a security test.

---

## 4. Library-version notes (verified Phase 1, 2026-12-03, Python 3.12.10, Windows x64)

Exact pins: `requirements.txt` (direct runtime), `requirements-dev.txt` (test tools), `requirements.lock` (full environment, 192 packages).

| Library | Version | Verified API facts (introspected, not remembered) | Impact |
|---|---|---|---|
| langgraph | 1.2.25 (checkpoint 4.3.2, checkpoint-sqlite 3.1.3) | `BaseCheckpointSaver` has `get_tuple`, `list(config, *, filter, before, limit)`, `put(config, checkpoint, metadata, new_versions)`, `put_writes(config, writes, task_id, task_path='')`, async variants, `delete_thread`, `get_next_version`. `interrupt(value, *, response_schema=None)`. `Command(graph, update, resume, goto)`. `SqliteSaver(conn, *, serde)` + `from_conn_string`. | `MSSQLCheckpointSaver` (Phase 6) must implement `put_writes(..., task_path)` and `delete_thread` (useful for retention, RES-04). |
| langchain-core / -openai | 1.8.5 / 1.8.5 | `RemoveMessage(id=...)` | As planned. |
| fastmcp | **4.2.6** (mcp 2.3.0) | `FastMCP.tool(name_or_fn, *, name, version, title, description, ...)`; `fastmcp.Client` exists | The plan says ≥ 2.10; 4.x is the current major. Phase 8 re-checks the tool and testing APIs before coding. |
| gradio | 6.33.0 (gradio_client 2.7.2) | `gr.Sidebar`, `gr.DownloadButton` exist. `gr.ChatMessage(content, role, metadata, options)`. **`gr.Chatbot` has no `type=` parameter** (messages format only). `gr.mount_gradio_app(app, blocks, path, ..., auth_dependency, allowed_paths, ...)`. `Blocks.queue(..., default_concurrency_limit)`. | Don't pass `type="messages"`. `auth_dependency` on the mount is useful for azure identity (Phase 12). |
| sqlglot | 30.37.0 | `TOP (5)` → `LIMIT 5`; `ISNULL` → `COALESCE`; `NULLIF` kept. **`DATEADD(MONTH,-12,x)` → `DATE(x, '-12 MONTH', 'floor')`** (with a warning). **`TRY_CAST` → plain `CAST`** (loses NULL-on-failure; warning). **`PERCENTILE_CONT … WITHIN GROUP` passes through unchanged**, though SQLite cannot run it. | Phase 4 `dialect.py` must detect `PERCENTILE_CONT` and return `LOCAL_UNSUPPORTED`, check the `DATEADD` output on the mirror, and add a custom `TRY_CAST` transform. |
| chromadb | 1.5.9 | `PersistentClient(path, settings, tenant, database)`. `EmbeddingFunction` has `__call__`, `name`, `get_config`, `build_from_config`. | A fake embedding function for unit tests must implement `name`/config (Phase 5). |
| pydantic / pydantic-settings | 2.14.4 / 2.16.4 | List fields read from `.env` are JSON-decoded unless annotated `NoDecode`. | `CORS_ALLOWED_ORIGINS` uses `Annotated[list[str], NoDecode]` + a comma splitter. |
| SQLAlchemy / alembic | 2.1.9 / 1.20.1 | — | Phase 6. |
| PyJWT | 2.15.1 | `jwt.PyJWK`, `RSAAlgorithm.to_jwk` | Token factory (tests) uses them. |

---

## 4a. Phase 1 decisions

| ID | Decision | Why |
|---|---|---|
| D1-1 | **Folder renamed `Ontology/` → `ontology/`** (C16). Windows treats them as one folder, so plan §2's `ontology/overlays` landed inside the input folder; on Linux (the Phase 14 container) they would be two paths. | Case-only path clash. The input `.md` now lives at `ontology/Fabric_Gold_Layer_Enterprise_Ontology (1) (1).md`. |
| D1-2 | `CONTEXT_COMPACT_AT` is a **fraction** of `CONTEXT_MAX_TOKENS` (default 0.75); `compact_at_tokens` = int(budget × fraction); compaction runs when tokens are strictly above it. | The plan says "default 75% of the budget"; CM-11 states the threshold as "75%". |
| D1-3 | `ADMIN_API_KEY_HASHES` = comma-separated `key_id:sha256hex` (a bare digest gets `key_id` = its first 8 hex chars). Entries that are not 64-hex are rejected, so a plain key can never be configured. `.env.example` ships it empty (admin routes disabled locally until set; required in azure). | KEY-08/KEY-09: rotation, key ids in the audit log, hashes only. No usable default key in the example file. |
| D1-4 | In `azure`, config refuses `JWT_DEV_SECRET` being set, `LLM_PROVIDER≠azure_openai`, `UI_REQUIRE_AUTH=false`, and binding `0.0.0.0` without auth. | More restrictive: JWT-10 (only RS256), plan §1.1, plan_ui §7. |
| D1-5 | There is **no** setting that can turn on a Gradio share link (`test_no_gradio_share_setting`). | SEC-10 groundwork. |
| D1-6 | `SESSION_IDLE_SUMMARY_MIN=0` disables the idle trigger (default 60 = on). | The plan calls the idle trigger optional. |
| D1-7 | Secrets are `SecretStr`, and `Settings.public_view()` masks every name in `SECRET_SETTING_NAMES`. | API-08 groundwork. |
| D1-8 | Test tools live in `requirements-dev.txt` (C11). `pytest.ini` adds markers `gate_night` and `real_llm` beyond the four required, and `--strict-markers`. | Validation plan uses NIGHT gates and real-LLM tests. |
| D1-9 | A static test enforces rule 3: no `src/` module except `src/config.py` references `APP_ENV`. | Execution rule 3. |

**Incident (fixed):** editing files with Windows PowerShell 5.1 `Get-Content`/`Set-Content` read UTF-8 as cp1252 and garbled non-ASCII characters in `Plan/execution_prompt.md`, `.env.example` and `src/config.py`. They were repaired (only the garbled runs re-decoded, BOMs removed), and a repo-wide search finds no remaining garbled sequences. From now on, edits go through the Edit tool or Python only.

---

## 5. Open questions (for the Phase 0 checkpoint)

1. **Python is not installed.** Which version should I target? 3.12 is recommended for wide wheel availability (`chromadb`, `pyodbc`, `pyarrow`). Install it via `winget install Python.Python.3.12`, then I create `.venv` in the repo.
2. **C2:** OK to exclude the undocumented-type key columns (`*_KEY`, `*_ID`) from the allowlist and the mirror until the workbook arrives?
3. **C3:** OK to delete the empty placeholders `main.py`, `src/mcp/mcp.py`, `src/services/service.py`?
4. **C6 / C7:** OK to add the `ChatSession` and `ExportFile` tables (not in plan §9.3)?
5. **Workbook:** can you supply `Fabric_Tables_Definition.xlsx`? Without it, every curated view and procedure stays unusable (C14). It would go under `ontology/source/`, git-ignored.
6. **Confidentiality before any push:** the ontology names a real company in a view purpose. Should `Ontology/` and `Plan/` be committed to the GitHub repo, or kept out of it?
