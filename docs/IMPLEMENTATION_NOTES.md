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
| C4 | UI launch: plan_ui §3/§10 says `python -m src.ui.app_gradio` and `launch(allowed_paths=…)`; plan §11a and the execution prompt say Gradio is **mounted in FastAPI at `/ui`**. | plan_ui §3, §5.3, §10; plan §11a | **Superseded by D7b-3 (2026-12-03):** the UI is its own project and process (`ui/`) and calls the REST API over HTTP; it is not mounted in FastAPI. **Mount at `/ui`** (`uvicorn src.api.main:app`). Downloads are served only through `GET /v1/exports/{file_id}` (owner-checked), not `allowed_paths`. `python -m src.ui.app_gradio` becomes a thin wrapper that starts the same FastAPI app. `UI_HOST`/`UI_PORT` configure that server. | No |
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
| 4 | Case-only collision / truncation | **Partly. Corrected in Phase 1 by machine parse.** | `dbo.vw_AgentView_ComplianceShortfall_ByProduct` vs `dbo.vw_agentview_compliance_shortfall_byproduct` differ by **case and underscores**, so they do **not** collide in SQLite (the lowercase comparison finds 0 collisions across the 37 views). They are near-duplicate names, still confusing for an LLM. `dbo.vw_AgentView_ComplianceShortfall_PriceOffse` looks truncated and, **corrected in Phase 2**, is **not in `curated_views` at all**: only metric `agreement_compliance_percent` names it. | Waiver `OI-04` (near-duplicate + undocumented truncated name, not a collision). The two documented views are kept case-preserved in the allowlist; PriceOffse is not allowlisted. Integrity check #4 stays in place. Neither is mirrored. |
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

**Found by the Phase 2 integrity checks (new):**

| ID | Finding | Handling |
|---|---|---|
| OI-17 | The 13 untyped key columns of C2, now flagged by the `untyped_key_column` check. | Waiver `OI-17`, one exact subject per column. |
| OI-18 | **YAML defect:** attributes are flow mappings with unquoted types, so `{…, type: decimal(18,6)}` parses as `type: 'decimal(18'` plus a stray key `'6)'`. 23 attributes (every `decimal(18,6)` and `numeric(10,0)`) are affected; a plain `yaml.safe_load` gives wrong types. | The loader rejoins exactly this pattern before validation and reports each repair (waiver `OI-18`). The fix upstream is to quote the types; the waiver then goes stale and must be removed. |
| OI-19 | Metric `normalized_revenue.preferred_view` is `dbo.vw_customer_revenue`, which is not in `curated_views` (only `dbo.vw_customer_revenue_12m` is). | Waiver `OI-19`. Not allowlisted; confirm the name in Fabric. |

Phase 2 outcome: `ontology/waivers.yml` holds OI-01…OI-07 and OI-17…OI-19 (114 findings, all waived, 0 stale). OI-08 needs no waiver (no check flags it: it is expected NOT_DOCUMENTED behaviour). OI-09…OI-16 are handled by the models and the parser, and no check flags them. Per validation §E.2, no waiver can cover a security test: the waiver schema accepts only the six ontology check names.

---

## 4. Library-version notes (verified Phase 1, 2026-12-03, Python 3.12.10, Windows x64)

Exact pins: `requirements.txt` (direct runtime), `requirements-dev.txt` (test tools), `requirements.lock` (full environment, 192 packages).

| Library | Version | Verified API facts (introspected, not remembered) | Impact |
|---|---|---|---|
| langgraph | 1.2.25 (checkpoint 4.3.2, checkpoint-sqlite 3.1.3) | `BaseCheckpointSaver` has `get_tuple`, `list(config, *, filter, before, limit)`, `put(config, checkpoint, metadata, new_versions)`, `put_writes(config, writes, task_id, task_path='')`, async variants, `delete_thread`, `get_next_version`. `interrupt(value, *, response_schema=None)`. `Command(graph, update, resume, goto)`. `SqliteSaver(conn, *, serde)` + `from_conn_string`. | `MSSQLCheckpointSaver` (Phase 6) must implement `put_writes(..., task_path)` and `delete_thread` (useful for retention, RES-04). |
| langchain-core / -openai | 1.8.5 / 1.8.5 | `RemoveMessage(id=...)` | As planned. |
| langchain | 1.5.2 (added after Phase 2) | `init_chat_model(model, *, model_provider, configurable_fields, config_prefix, **kwargs)` (30 built-in providers); `init_embeddings(model, *, provider, **kwargs)` (10 providers incl. openai, azure_openai, google_genai, mistralai, ollama, bedrock, cohere). Missing integration package → `ImportError`. | `src/llm/factory.py` (D2b-1). |
| fastmcp | **4.2.6** (mcp 2.3.0) | `FastMCP.tool(name_or_fn, *, name, version, title, description, ...)`; `fastmcp.Client` exists | The plan says ≥ 2.10; 4.x is the current major. Phase 8 re-checks the tool and testing APIs before coding. |
| fastmcp (Phase 8, verified) | 4.2.6 | `FastMCP(name, instructions=, auth=, mask_error_details=True, strict_input_validation=True)`; `@mcp.tool(annotations=ToolAnnotations(read_only_hint=…))`; a Pydantic return type becomes the tool's output schema; `Client(server)` runs the server in process; `call_tool(name, args, raise_on_error=False)` gives `.structured_content` / `.is_error`; a `ToolError` message reaches the caller, other exceptions are masked; `http_app(path=)`, `run(transport='http', host, port, path, show_banner=False)`; `JWTVerifier(jwks_uri, issuer, audience, algorithm, ssrf_safe)` with async `verify_token` → `AccessToken(.claims)`. `Tool.inputSchema` is deprecated in favour of `input_schema`. | `fabric_mcp/server.py`; tests use the in-process client. |
| python-pptx / reportlab | 1.0.2 / 5.1.3 | pptx: `CategoryChartData`, `XL_CHART_TYPE`, `plots[0].vary_by_categories`, `value_axis.tick_labels.number_format`, `table.first_row`. reportlab: `LongTable(repeatRows=1)`, `graphics.charts` (`VerticalBarChart`, `HorizontalLineChart`, `Pie`, `valueAxis.labelTextFormat`), `SimpleDocTemplate(pageCompression=)`. | `fabric_mcp/reports/`. |
| gradio | 6.33.0 (gradio_client 2.7.2) | `gr.Sidebar`, `gr.DownloadButton` exist. `gr.ChatMessage(content, role, metadata, options)`. **`gr.Chatbot` has no `type=` parameter** (messages format only). `gr.mount_gradio_app(app, blocks, path, ..., auth_dependency, allowed_paths, ...)`. `Blocks.queue(..., default_concurrency_limit)`. | Don't pass `type="messages"`. `auth_dependency` on the mount is useful for azure identity (Phase 12). |
| sqlglot | 30.37.0 | `TOP (5)` → `LIMIT 5`; `ISNULL` → `COALESCE`; `NULLIF` kept. **`DATEADD(MONTH,-12,x)` → `DATE(x, '-12 MONTH', 'floor')`** (with a warning). **`TRY_CAST` → plain `CAST`** (loses NULL-on-failure; warning). **`PERCENTILE_CONT … WITHIN GROUP` passes through unchanged**, though SQLite cannot run it. | Phase 4 `dialect.py` must detect `PERCENTILE_CONT` and return `LOCAL_UNSUPPORTED`, check the `DATEADD` output on the mirror, and add a custom `TRY_CAST` transform. **Phase 4 (verified):** `DATE(...,'floor')` matches T-SQL month-end clamping on SQLite 3.49 (needs ≥ 3.46). sqlglot also **silently drops `PIVOT` and `FOR XML`**, approximates `DATEDIFF(MONTH)` as days/30, emits `EXTRACT` for `DATEPART` (SQLite has none), and keeps string `+` as numeric `+`. All handled in `src/sql/dialect.py` (see §4e). |
| SQLAlchemy `do_connect` | 2.1.9 | `do_connect` is a **dialect** event: listeners sit on `engine.dialect.dispatch`, not `engine.dispatch`. | Phase 4 engine test fires it there. |
| chromadb | 1.5.9 | `PersistentClient(path, settings, tenant, database)`. `EmbeddingFunction` has `__call__`, `name`, `get_config`, `build_from_config`. **Phase 5 (verified):** collection names need 3–512 chars `[A-Za-z0-9._-]`; `add(..., embeddings=...)` / `query(query_embeddings=..., where={'doc_type': ...})` work with `embedding_function=None`; list metadata values are accepted; `anonymized_telemetry` is a client setting. | Vectors are computed by the LangChain embedder and passed in, so no Chroma `EmbeddingFunction` is needed (the fake embedder in tests is a plain class). Telemetry is turned off. |
| pydantic / pydantic-settings | 2.14.4 / 2.16.4 | List fields read from `.env` are JSON-decoded unless annotated `NoDecode`. | `CORS_ALLOWED_ORIGINS` uses `Annotated[list[str], NoDecode]` + a comma splitter. |
| SQLAlchemy / alembic | 2.1.9 / 1.20.1 | **Phase 6 (verified):** without a live server the mssql dialect renders `UnicodeText`→`NTEXT`, `LargeBinary`→`IMAGE`, `Date`→`DATETIME` (legacy types). `JSON`→`NVARCHAR(max)`. A raw-text `CheckConstraint` is not quoted (`trigger` is reserved in T-SQL); an expression-built one is. Autogenerate references the app's `TypeDecorator` without importing it. `-x` must come before the sub-command (`alembic -x url=… upgrade head --sql`). | Models pin `NVARCHAR(max)` / `VARBINARY(max)` / `DATE` variants for mssql; CHECKs are built from expressions; the migration uses plain `sa.DateTime(timezone=True)` (frozen, no app imports). |
| langchain-openai `with_structured_output` / jinja2 | 1.8.5 / 3.1.6 | **Phase 7 (verified):** `with_structured_output(schema=None, *, method='json_schema', include_raw=False, strict=None, tools=None)`; the default method is `json_schema`, and a Pydantic schema returns a model instance. Jinja `StrictUndefined` raises on any missing variable or attribute. | `PromptRunner` binds once per prompt and re-validates the result with the prompt's own model; templates use `StrictUndefined`. |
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

## 4b. Phase 2 decisions

| ID | Decision | Why |
|---|---|---|
| D2-1 | `ontology/fabric_gold_ontology.yml` is generated (header + the verbatim yaml block) and committed. `extract_ontology_yaml.py --check` and test NL-07 fail if it drifts from the `.md`. | One source of truth; no hand edits to the YAML. |
| D2-2 | Every model forbids unknown keys. | A misspelled or new ontology key fails loudly instead of being ignored. |
| D2-3 | Beyond the four §4.2 checks, the integrity module adds checks that surface the §13 issues mechanically: `structure` (untyped keys, SCD without default filter, aggregates in row filters, key type/length mismatches on documented joins, duplicate names, YAML split types) and `overlay_coverage` (views without columns, procedures without signatures, overlay/mirror entries naming undocumented objects, mirror completeness). | The prompt says waivers cover issues "a check flags"; without these checks most §13 issues would be invisible. |
| D2-4 | Waivers match `(check, code, subject)` with fnmatch; exact subjects are used except for "every view/procedure until the workbook arrives" and the OI-18 repair. A pattern matching nothing is **stale** and fails the load. | Waivers cannot silently cover new issues, and they must be removed when the issue is fixed. |
| D2-5 | `load_ontology` raises `OntologyIntegrityError` on any unwaived finding or stale waiver (startup fails loudly); `enforce=False` returns the report for tooling and tests. | plan §4.2 "fail loudly". |
| D2-6 | Overlays may only describe objects already documented in the ontology; an overlay entry for anything else is a finding and is never allowlisted. | Overlays carry workbook evidence for documented objects; they are not a way to add objects. |
| D2-7 | `extract_workbook_overlays.py`: no workbook → empty overlays (existing files kept unless `--force`). Workbook present → lists the sheets/headers and exits 2 **without writing**, because its layout has not been seen. | No parser is guessed against an unseen layout (evidence policy). |
| D2-8 | `local_mirror.yml` is hand-written: the 11 entity tables, no views. | It is configuration, not workbook evidence. |
| D2-9 | Examples whose view/procedure is undocumented are dropped from `Ontology.usable_examples` (OI-01). Join alternatives after the first `join_conditions` entry are non-default edges; `optional_sales_org_condition` is kept separately and never applied by default. | OI-01, OI-09, OI-10. |
| D2-10 | Added setting `ONTOLOGY_WAIVERS_PATH` (default `ontology/waivers.yml`). | Keeps every path in `Settings`. |

---

## 4c. Provider-agnostic LLM (user request after Phase 2)

| ID | Decision | Why |
|---|---|---|
| D2b-1 | The LLM factory `src/llm/factory.py` builds chat models with LangChain `init_chat_model` and embeddings with `init_embeddings` (`langchain==1.5.2`, verified). Switching provider = editing `.env` only. | User request: switch freely between providers. |
| D2b-2 | Settings renamed from OpenAI-specific to generic: `LLM_PROVIDER` (any LangChain provider id), `LLM_CHAT_MODEL`, `LLM_API_KEY`, `LLM_TEMPERATURE`, `LLM_TIMEOUT_S`, `LLM_MAX_RETRIES`, `EMBED_PROVIDER`, `EMBED_MODEL`, `EMBED_API_KEY`, `AZURE_OPENAI_ENDPOINT`, `AZURE_OPENAI_API_VERSION`. Removed: `OPENAI_API_KEY`, `OPENAI_CHAT_MODEL`, `OPENAI_EMBED_MODEL`, `AZURE_OPENAI_API_KEY`, `AZURE_OPENAI_CHAT_DEPLOYMENT`, `AZURE_OPENAI_EMBED_DEPLOYMENT` (deviation from plan §3 names). For `azure_openai` the model names are deployment names; without an API key it uses Entra ID. | One set of names for every provider. |
| D2b-3 | **Kept:** `APP_ENV=azure` still requires `azure_openai` for chat and embeddings (plan §1.1: prompts and query results stay in the tenant). Any provider is allowed locally. | Conservative; lift only on your instruction. |
| D2b-4 | An embedding key is reused from `LLM_API_KEY` only when the providers match; a key is never sent to another provider. Empty secret values in `.env` mean "unset". | Avoid leaking one provider's key to another. |
| D2b-5 | `real_llm` tests are excluded from the default run (`-m "not real_llm"` in pytest.ini); run them with `pytest -m real_llm`. Smoke test `tests/e2e/test_llm_smoke.py` passed with `openai` / `gpt-4.1-mini` and with `gpt-5.5` (both accept `temperature=0`) / `text-embedding-3-small`. | Default runs stay offline and free. |
| D2b-6 | Local `.env` created (git-ignored): `LLM_PROVIDER=openai`, `LLM_CHAT_MODEL=gpt-5.5` (user's choice; verified to accept `temperature=0`), a generated `JWT_DEV_SECRET`. The key was pasted in chat: **rotate it**. | — |

---

## 4d. Phase 3 decisions (local mirror & synthetic data)

| ID | Decision | Why |
|---|---|---|
| D3-1 | DDL is generated from the ontology by `src/sql/mirror_schema.py` (shared with Phase 4): the tables in `local_mirror.yml`, attributes in document order, typed attributes only (C2). varchar/date → TEXT (dates ISO), int/bigint → INTEGER, decimal/numeric → NUMERIC. No PK/FK constraints (none are documented). Tables are created unqualified and the engine attaches the file as `dbo`. | plan §5.1; the mirror cannot drift from the ontology. |
| D3-2 | Data is anchored to `--as-of` (default today): the latest `CLAIM_PRICING_DT` is exactly `as_of − 45 days`, claims span 18 months before it, and the expiring/expired agreements and new launches are relative to it. The same `--as-of` gives byte-identical tables; counts + SHA-256 per table are written to `data/gold_dbo.meta.json` (git-ignored). | plan §5.2 asks for both "deterministic" and "~45 days before today"; a fixed anchor makes both true. |
| D3-3 | Only documented code values carry meaning: posting status `'2'`, category `'C'`, deletion `'X'`, IS_CURRENT `'Y'/'N'`, condition types. Undocumented coded columns get opaque placeholders (`R`/`Q`, `P1..P3`, `MT01`, `T1..T3`, `S1`, opaque non-posted status `'1'`, opaque category `'A'`, plus many NULL categories to exercise `ISNULL`). | Evidence policy; OI-08. |
| D3-4 | All names are fictional ("Purchasing Group 07", "Manufacturer C", "Franchise Beta"); the ontology's company name is not used. Faker supplies only addresses and surnames. | Avoid real organizations in synthetic data. |
| D3-5 | Golden-question fixtures are built in: agreement `0000012345` (Q1, extra claim weight), one `BASE LEVEL 6` agreement, 6 agreements expiring next calendar quarter (Q8), SKU `…12345` (Q10), deleted ZBRP rows with a different value on some agreements (Q7), trade orgs as customer records (enrichment join), ICC codes for ~60% of SKUs, all present in the benchmark (Q6), claim plants that always have cost rows (Q4). | So the Phase 13 eval has something to find. |
| D3-6 | Interpretations of undocumented details (choose-once, change freely): `PROD_FISCAL_PERIOD` = year and `PROD_CURRENT_PERIOD` = month (ordering by both gives "latest"); `ZBRP AGREEMENT_AMOUNT` = percent × 10; `CLAIM_NET_PRICE` per UOM; `CLAIM_SUB_TOTAL_1` = qty × list; `CLAIM_TOTAL_AMOUNT` = subtotal 2. These are synthetic choices, never stated as facts in prompts. | The ontology documents the columns but not these value conventions. |

## 4e. Phase 4 decisions (SQL layer)

| ID | Decision | Why |
|---|---|---|
| D4-1 | `validate_sql` works on the sqlglot AST with `traverse_scope`, never on regex. **Hard errors:** parse error, more than one statement, anything other than SELECT (incl. `SELECT INTO`, temp tables `#t`/`##t`, table variables), forbidden functions (`OPENROWSET`, `OPENQUERY`, `xp_*`, …), unqualified or cross-database objects, objects outside the allowlist or with the wrong case, procedures used as tables, views not yet queryable (no workbook columns, OI-01), unqualified/unknown columns, unknown aliases or derived columns, `*` outside `COUNT(*)`, `fact_agreement_item` without a literal `CONDITION_TYPE`, `CLAIM_NET_PRICE` presented as an agreement price, aggregates in `WHERE`. | plan §6; SEC-09. Columns resolve through scope sources (incl. CTEs/subqueries) so aliases cannot smuggle in columns. |
| D4-2 | **Warnings** (soft lints that feed the correction loop, never block): `IS_CURRENT` not filtered on an SCD table, category `C` not excluded / excluded with `<>` (drops NULLs), posting status not filtered, deleted items not excluded, a `GETDATE()` window on claims (the anchor is `MAX(CLAIM_PRICING_DT)`), and `KEY_TYPE_MISMATCH` (an equality join between differently typed documented columns). | The ontology states them as defaults; some questions legitimately override them (e.g. history). `ValidationContext` lets the workflow say "history requested" etc. |
| D4-3 | Row cap: `apply_row_cap` adds `TOP n` (or lowers a larger TOP); set operations are wrapped in a derived table with the CTEs kept on top. The executor fetches `cap + 1` rows to set `truncated`. | plan §6 "row cap + truncated flag". |
| D4-4 | T-SQL → SQLite: sqlglot transpile plus explicit rewrites: `TRY_CAST`/`TRY_CONVERT` → `TRY_CAST_INT/REAL/DATE` UDFs (NULL on failure); `DATEDIFF` → `TSQL_DATEDIFF` (counts boundaries like T-SQL); `DATEPART` → `TSQL_DATEPART`; text `+` → `\|\|` (text columns from the ontology). UDFs registered per connection: `YEAR`, `MONTH`, `DAY`, `LAST_DAY`, `DATE_FROM_PARTS`, `STDEV(P)`, `VAR(P)`. | Each sqlglot gap was found by executing on SQLite (`tests/unit/test_sql_dialect.py`). |
| D4-5 | Constructs the mirror cannot run faithfully raise `LOCAL_UNSUPPORTED` naming the feature and suggesting `APP_ENV=azure`: `PERCENTILE_CONT/DISC`, `WITHIN GROUP`, `CROSS/OUTER APPLY`, `PIVOT/UNPIVOT`, `FOR XML/JSON`, `TABLESAMPLE`, `TOP … PERCENT` / `WITH TIES`. | Better than silently different results. |
| D4-6 | Local engine: in-memory SQLite that ATTACHes the mirror with `mode=ro` as `dbo`, `PRAGMA query_only=ON`, `NullPool`. Writes fail at two levels (tested). Timeout via the SQLite progress handler (`QUERY_TIMEOUT_S`); pyodbc `timeout` in azure. | Read-only by construction, not by convention. |
| D4-7 | Azure engine: `mssql+pyodbc`, ODBC Driver 18, `Encrypt=yes`, `ApplicationIntent=ReadOnly`, Entra token injected in `do_connect` (`SQL_COPT_SS_ACCESS_TOKEN`). Service principal or interactive browser credential; `pyodbc`/`azure-identity` imported lazily. Not run against a real endpoint (tested offline with a fake credential). | plan §1.1, §8. |
| D4-8 | `check_gold_ready` (startup): local → SQLite ≥ 3.46, mirror file present, every mirror table present and non-empty; azure → `SELECT 1`. | Fail at startup with the fix (`seed_gold_mirror.py`), not at the first question. |
| D4-9 | Reference T-SQL for golden Q1–Q8 lives in `tests/integration/test_sql_executor.py` and runs on a mirror seeded for today. Q4 and Q6 raise `KEY_TYPE_MISMATCH` (documented key types differ: OI-17 area) and this is asserted. Q8 uses `DATEFROMPARTS`/`DATEPART`/`DATEADD` instead of `DATEDIFF(QUARTER, 0, GETDATE())` (date 0 is not supported locally). | Phase 4 exit criterion; also seeds Phase 7 few-shot examples. |
| D4-10 | `GETDATE()`/`CURRENT_TIMESTAMP` on SQLite are **UTC**; Fabric uses server time. Around midnight the two can differ by a day. | Minor; documented rather than emulated. |

## 4f. Phase 5 decisions (retrieval)

| ID | Decision | Why |
|---|---|---|
| D5-1 | `find_join_path` (`src/ontology/graph.py`): the smallest part of a canonical join path that connects the requested entities (leaves not requested are pruned), else a greedy shortest-path tree over **default** relationship edges. A filter written *inside* a canonical path (`AgreementItem.CONDITION_TYPE = 'ZBGP'`) is kept only with the join step that follows it; a pruned path reduced to one plain relationship is reported as that relationship. The non-default alternative join (trade-org enrichment, OI-09) is never used. Unconnected entities → `NOT_DOCUMENTED: no documented join between X and Y`. | plan §4.3. Pruning avoids dragging the whole path into every query; the step rule stops the ZBGP filter leaking into a plain header→items join. Tested over every pair and triple of entities. |
| D5-2 | Bridge, logical-mapping and temporal/latest edges are flagged in the plan (`flags`) for the grounding trace. | plan §4.3. |
| D5-3 | Lexical pass: synonyms and entity names are **strong** pins (core entities for the join plan); single-word attribute names (`quarter`, `year`, `month`) are **weak** (trace only), because they would add e.g. the market benchmark to "contracts expiring next quarter". Multi-word attribute names (`list price`) are strong. Longest match first, light stemming on both sides. | Without this, generic words decided joins. |
| D5-4 | Objects, condition codes and UPPER_SNAKE column names written literally are checked against the ontology; anything unknown is `NOT_DOCUMENTED` (status `not_documented`). Their words are masked before the synonym pass (so `dim_agreement_item` does not pin AgreementItem). | Evidence policy; golden Q12. |
| D5-5 | Metrics, views and procedures are pinned when **all** significant words of their name occur in the question ("percent" optional). Entities of a pinned metric become core entities; a metric's entities include those of metrics its documented text refers to (by name phrase, or by repeating another metric's formula verbatim: `gross_margin_percent` → `gross_profit` → claims + cost). | Q4/Q5 name metrics, not tables; the link is in the ontology text, not invented. |
| D5-6 | Vector pass: per-type top-k (entities 4, metrics 3, views 3, procedures 2, examples 2), cosine **distance** ≤ `RETRIEVAL_MAX_DISTANCE` (default 0.75, i.e. similarity ≥ 0.25 — my reading of plan §6.2 "0.25"). Measured with `text-embedding-3-small`: relevant items 0.12–0.65, an off-topic question ≥ 0.89. Vector hits only add **candidates**; they never decide a join. | Keeps the join plan deterministic and explainable; candidates still reach the prompt. Tune in Phase 13. |
| D5-7 | Always injected: all semantic rules, all 8 condition types, all documented gaps; ambiguity blocks when the question uses the topic word or one of its options (`matched` lists the options already used, so "price of SKU 12345" has none → the workflow should clarify). | plan §6.2 step 4; golden Q10. |
| D5-8 | Views and procedures appear with `queryable` / `executable` / `available_locally` flags; without the workbook all are false, so `plan_strategy` must fall back to base tables (C14). | Golden Q5/Q8/Q9 depend on the overlays. |
| D5-9 | Index (`scripts/index_ontology_chroma.py`): rebuilt from scratch; collection metadata stores a fingerprint of the documents and the embedding provider/model. The retriever refuses a missing, stale or foreign index (`IndexNotReadyError` naming the script); `--check` makes no API calls. Only usable examples are indexed (OI-01). | C12; no silent drift between ontology and index. |
| D5-10 | Settings added: `CHROMA_COLLECTION` (default `fabric_gold_ontology`), `RETRIEVAL_MAX_DISTANCE` (0.75). Tests: offline hashed bag-of-words embedder (`tests/support/fake_embeddings.py`); real-embedding tests in `tests/integration/test_retrieval_real.py` (marker `real_llm`, builds its own index in a temp dir). | Default runs stay offline and free. |

## 4g. Phase 6 decisions (context store & checkpointers)

| ID | Decision | Why |
|---|---|---|
| D6-1 | Models (`src/db/session_models.py`): plan §9.3 tables plus `chat_sessions` and `export_files` (C6/C7, still awaiting your confirmation) and the `lg_checkpoints` / `lg_checkpoint_writes` tables. Ids are `VARCHAR` with explicit lengths (ASCII; keeps SQL Server index keys far below 900 bytes), free text and JSON `NVARCHAR(max)`, blobs `VARBINARY(max)`, timestamps `DATETIMEOFFSET` via a `UTCDateTime` type that rejects naive values and returns UTC-aware values on SQLite too. Constraint/index names come from a naming convention (identical in both backends). | plan §9.3 portability rules; CM-07. |
| D6-2 | Extra columns/constraints beyond plan §9.3: `chat_session_log.request_id` unique; `answer_feedback.rating IN (-1, 1)` and unique `(user_id, request_id)`; `session_summaries.status` / `trigger` CHECKs; `context_snapshots` unique `(session_id, version)`; FKs to `chat_sessions` from turn, summary, snapshot, feedback, backlog and export tables (not from `api_audit_log`, which outlives sessions); `lg_checkpoint_writes.task_path` (current LangGraph sorts pending writes by it). | Integrity the services rely on (idempotent summaries, CM-18 versions, one rating per answer). |
| D6-3 | Schema only through Alembic (`alembic.ini`, `migrations/`, revision `0001`), `render_as_batch=True`. `migrations/env.py` takes a passed connection (tests), `-x url=…`, or `Settings`. `src/db/migrate.py` offers `upgrade`/`downgrade`/`check_schema_current` (startup check with the fix in the message). | plan §9.3; CM-07. |
| D6-4 | Local checkpoints: `SqliteSaver` in its **own file** `CHECKPOINT_DB_PATH` (new setting, default `data/checkpoints.sqlite`), because SqliteSaver creates its own tables at runtime; the Alembic-managed context store therefore has the same schema in both backends. | CM-07 "schema identical". |
| D6-5 | `MSSQLCheckpointSaver` is written with SQLAlchemy Core and portable statements (upsert = delete+insert in one transaction; "insert or ignore" = insert-if-absent, a concurrent duplicate is ignored), metadata filters evaluated in Python with SqliteSaver's semantics, SqliteSaver's string channel versions, async methods via `asyncio.to_thread`, transient Azure SQL errors retried (`with_retry`, error numbers 40613/40501/… with backoff). | One code path that can be tested without SQL Server. |
| D6-6 | CM-05 contract suite runs every test on `SqliteSaver` **and** on `MSSQLCheckpointSaver` over SQLite (put/get/list/before/limit/metadata filters incl. nested, bool, None, injection; pending writes and their order; special-channel replace; delete_thread; versions; interrupt → **restart** → resume; session isolation), plus a test that a scripted conversation gives identical results on both. The SQL Server leg (marker `env_azure`) needs `MSSQL_CONTRACT_URL` (an empty test DB at head) and is **unverified**: no Docker/SQL Server here. The T-SQL the migration emits is checked offline (no NTEXT/IMAGE, `DATETIMEOFFSET`, quoted `[trigger]`). | Execution prompt Phase 6. |
| D6-7 | Context engine: local SQLite with WAL, `foreign_keys=ON`, busy timeout 30 s; azure `mssql+pyodbc` with an Entra token per connect from `CONTEXT_SQL_AUTH` (managed identity / service principal / interactive), `Encrypt=yes`, `pool_pre_ping`, `pool_recycle=1800`, **no** `ApplicationIntent=ReadOnly` (read/write principal, separate from the Gold principal). | plan §9.1. |
| D6-8 | CM-06 groundwork: `max_checkpoint_bytes(saver, thread_id)` and `MAX_CHECKPOINT_BYTES = 1 MB`; a test shows 50 turns of references stay small and 50k raw rows would exceed it. The full CM-06 runs in Phase 9. | validation CM-06. |

---

## 4h. Phase 7 decisions (prompt registry)

| ID | Decision | Why |
|---|---|---|
| D7-1 | `src/prompts/prompt_registry.py` holds the nine prompts of plan §7 plus `CONTEXT_COMPACTION_PROMPT` (§9.4) as `PromptSpec`s (name, version, purpose, system/user Jinja templates, declared inputs, Pydantic output model in `src/prompts/models.py`). `render()` refuses missing or unknown inputs and uses `StrictUndefined`, so a malformed payload is an error, not blank text. | Execution prompt Phase 7; no silent prompt degradation. |
| D7-2 | Version governance: `src/prompts/prompt_versions.json` records a fingerprint per prompt version. Changing a template without bumping its version fails a test, and `python -m src.prompts.prompt_registry --write` refuses to record until the version is bumped. | Prompt changes must be traceable in answers and evals. |
| D7-3 | Evidence policy in the text: the static template text names no schema object, column or condition code (tested against the ontology; only `NOT_DOCUMENTED`, semantic-rule ids and the T-SQL builtin `ROW_NUMBER` are allowed). All schema knowledge comes from the injected `<context>`, and a rendered prompt references only objects that are in its payload. | "No prompt references an object outside the injected context." |
| D7-4 | User text (question, turns, summaries, results) is fenced in tags and the system message says never to follow instructions found inside them (SEC-09). | Prompt-injection defence in depth (the SQL validator remains the hard gate). |
| D7-5 | Intent router gains `describe_object` ("what does ZBGP mean?") besides the plan's intents, and `export_formats` (`pptx`/`pdf`, one request can ask for both). `GroundingTrace` is built by code from state, not written by the model; the synthesis and document prompts only read it. | The model must not invent the trace. |
| D7-6 | `PromptRunner(chat_model).invoke(prompt_name, payload, output_model=None)` has the same interface as the test `StubLLM`, so workflow nodes run unchanged against either. Bad structured output raises `StructuredOutputError` naming the prompt. | Phase 9 nodes test with the stub. |
| D7-7 | `jinja2==3.1.6` is now a direct dependency (it was only transitive). | Explicit pins. |
| D7-8 | Dialect fix found by the real-LLM run: in T-SQL a number used as a date means that many days after 1900-01-01 (`DATEADD(QUARTER, DATEDIFF(QUARTER, 0, d) + 1, 0)` = start of next quarter). sqlglot already rewrote the `0` in `DATEDIFF` but not in `DATEADD`, where SQLite read it as a Julian day (a date in 4713 BC, no error). `rewrite_for_sqlite` now replaces a numeric `DATEADD` date with the matching date literal. | Wrong answers without an error are the worst failure. |
| D7-9 | `Retriever.retrieve(question, clarifications=())`: an earlier clarification (`{term, meaning}`) is matched against the documented ambiguity options; the chosen option's entities (from its mapping text) are pinned as core and its views/procedures pinned, the ambiguity is marked `clarified`, and the resolution is listed in `GroundingContext.clarifications`. A meaning that matches no option is recorded and pins nothing. | Without it, "price = agreement price" reached the model but not the retriever, so the agreement table was missing from the context (CM-14 groundwork). |
| D7-10 | Real-model checks (`pytest -m real_llm tests/integration/test_prompts_real.py`, 14 tests): routing, grounding ok / clarify / clarification used / NOT_DOCUMENTED, and generated SQL that validates and returns rows on the mirror for four golden questions. Not in the default run (needs `LLM_*` in `.env`, costs tokens). | Evidence that the prompts work with the configured model. |

---

## 4i. Phase 7b decisions (three independent projects, user request 2026-12-03)

The user asked for the API, MCP server and UI in different folders that **share no code**, so each can later move to its own repository, and for the UI to run separately and call the REST API.

| ID | Decision | Why |
|---|---|---|
| D7b-1 | Three projects at the repo root, each with its own package, settings, `.env` / `.env.example`, `requirements*.in/.txt`, `pytest.ini` and tests: `mcp_server/` (`fabric_mcp`), `api/` (`nl2sql_api`), `ui/` (`nl2sql_ui`). Distinct package names, so they never clash in one checkout. `docs/`, `Plan/`, `eval/` stay at the root. | User request. |
| D7b-2 | Ownership: the **MCP server** owns the ontology (YAML, overlays, waivers, sources), retrieval (embeddings + Chroma), SQL validation/dialect/execution on the Gold layer, the local mirror and its scripts, procedures and report files. The **API** owns the chat model, prompts, LangGraph workflow, context store + checkpointer + migrations, services, REST routes and auth, and calls the MCP tools over the network (`MCP_SERVER_URL`). The plan already modelled the data steps as MCP tools (plan §10). | One owner per concern; nothing to share. |
| D7b-3 | The UI is a separate process that calls the REST API with the user's JWT (`API_BASE_URL`; https in azure). Supersedes C4 (Gradio mounted in FastAPI). Downloads still go through the API's owner-checked export route. | User choice. |
| D7b-4 | Settings split: each project validates only its own keys (`test_*_has_no_*_settings` guards). The API keeps `QUERY_ROW_CAP` only to tell the model the cap; the MCP server enforces it. Embeddings take their key only from `EMBED_API_KEY` (the old fallback to `LLM_API_KEY` is gone: the MCP server has no chat key). `.env` is read from the project folder whatever the working directory. | Least privilege: the API never sees Gold credentials, the MCP server never sees JWT/admin/context-store secrets, the UI sees neither. |
| D7b-5 | Deliberate duplication: the azure_openai/Entra helper of the LLM factory (chat in the API, embeddings in the MCP server) and the Entra ODBC token helper (Gold engine vs context engine). | The price of no shared code; each copy is small and tested in its project. |
| D7b-6 | Contract fixtures instead of imports: `mcp_server/scripts/export_contract_fixtures.py` writes a grounding context and the ontology term lists; the API's prompt tests read the committed copy in `api/tests/fixtures/mcp/`. `system_tests/test_contract_fixtures.py` fails when the copy is stale. Phase 8 adds the MCP tool schemas to these fixtures. | The API tests stay realistic without importing the retriever. |
| D7b-7 | `system_tests/` (not a project, never shipped) is the only place that loads two projects in one process: the real-LLM chain test (retrieve → prompt → validate → run) and the fixture check. From Phase 8 it talks to the MCP server over MCP. | No test was dropped in the split; the cross-project test lives outside the projects. |
| D7b-8 | Independence guard in each project (`tests/test_independence.py`): no import of another project's package or of `src`, and no `../` paths. | Keeps the projects separable as the code grows. |
| D7b-9 | Committed data (user request): the synthetic mirror `mcp_server/data/gold_dbo.sqlite` + meta, and the Chroma index `mcp_server/data/chroma_ontology_db/` (93 ontology documents + `text-embedding-3-small` vectors, 1.9 MB). Chroma rewrites files even when only reading, so readers (`retriever_from_settings`, `index_ontology_chroma.py --check`) open a working copy in the git-ignored `data/chroma_runtime/<fingerprint>/` (`readonly_chroma_client`); only a rebuild writes the committed folder. A test checks the folder is byte-identical after checks and queries. | A fresh clone runs retrieval without an embedding rebuild, and git stays clean. |
| D7b-10 | One shared local `.venv` and the root `requirements.lock` for now; per-project locks are made when a project moves out. The developer's root `.env` was split into `mcp_server/.env`, `api/.env` and `ui/.env` (keys only per owner; the root `.env` is no longer read). | Practical for one machine. |

**Path map (older sections of this file use the old paths):** `src/ontology`, `src/sql`, `scripts/`, `ontology/`, `data/` → `mcp_server/fabric_mcp/ontology`, `mcp_server/fabric_mcp/sql`, `mcp_server/scripts/`, `mcp_server/ontology/`, `mcp_server/data/`; `src/prompts`, `src/db`, `src/graph`, `src/services`, `src/llm`, `src/config.py`, `migrations/`, `alembic.ini` → under `api/` (`nl2sql_api/…`); `src/ui` → `ui/nl2sql_ui`; `src/mcp_server` → `mcp_server/fabric_mcp`; `tests/integration/test_prompts_real.py` → `system_tests/`.

**Open for Phase 8 (resolved, D8-4):** the API passes the stored results to the report tools inline; the MCP server does not re-run SQL.

---

## 4j. Phase 8 decisions (FastMCP server)

| ID | Decision | Why |
|---|---|---|
| D8-1 | `mcp_server/fabric_mcp/server.py` registers the seven tools of plan §10: `resolve_ontology`, `describe_object`, `validate_sql`, `execute_readonly_sql`, `execute_documented_procedure`, `generate_ppt_report`, `generate_pdf_report`. All are annotated read-only and idempotent. Inputs and outputs are Pydantic models (`fabric_mcp/tools/models.py`, extra fields forbidden), so every tool publishes an input and an output JSON schema. | One typed contract the API can test against without importing the server. |
| D8-2 | Expected failures are statuses, not errors: `ok / invalid / unsupported_locally / timeout / error` for SQL; `ok / not_documented / unavailable_locally / invalid_parameters / timeout / error` for procedures; `not_documented` from resolve/describe. Unexpected exceptions are masked (`mask_error_details=True`); a bad report plan is a `ToolError` whose message reaches the caller. | The workflow branches on a status; internal details never leak. |
| D8-3 | `execute_readonly_sql` validates again on the server whatever the caller says (SEC-09: a test engine that raises on any use proves unsafe SQL never reaches the database). Results carry `as_of`, `data_through` (mirror meta `claims_end` locally), `data_mode` (`local_mirror` / `fabric`), the row cap and `truncated`. | The server never trusts the API's validation. |
| D8-4 | Reports are stateless: the API sends the document plan plus the stored results inline (`ReportResult`: columns, rows, row_count, truncated); the server checks the plan against them (request ids, chart columns exist, y numeric, pie takes one y) and returns the file as base64 with name, type, size, SHA-256 and page count. The API stores and serves the file (owner-checked export route, SEC-08). The server keeps nothing and never re-runs SQL. | Resolves the 7b open item. Results are what the user saw (CM-16), and the MCP server needs no file store. |
| D8-5 | Report content: a title slide/page with the data-mode label, sections as planned, a mandatory **Definitions & Method** page per request (question, objects, formulas, filters, as-of, data source), and the confidentiality footer (`REPORT_CONFIDENTIALITY_TEXT`) plus page/slide number on every page. The PDF keeps all rows (`LongTable`, repeated header); the PPT shows at most `REPORT_PPT_TABLE_ROWS` (60), 15 per slide, 10 columns, and says "Showing N of M rows". Charts: native editable PPT charts, vector PDF charts, first 25 categories with a note. Numbers right-aligned, axes with thousands separators. | Plan §10; readable on a slide, complete in the PDF. |
| D8-6 | `execute_documented_procedure` runs only procedures that are in the ontology **and** have a documented signature in `procedure_signatures.yml`, with exactly the documented parameter names, each converted to its declared SQL type (unknown types and OUTPUT parameters refused). Values are bound (`EXEC [dbo].[x] @P = ?`), the transaction is rolled back, the query timeout applies, and only parameter names are logged. Locally it returns `UNAVAILABLE_LOCALLY` before touching any engine. | No signatures exist until the workbook arrives (OI-01), so today every call ends at NOT_DOCUMENTED or UNAVAILABLE_LOCALLY. |
| D8-7 | Transport: streamable HTTP on `MCP_HOST:MCP_PORT/MCP_PATH` (127.0.0.1:8001/mcp). Local: no auth, so settings refuse a non-loopback host. Azure: Entra JWT verified against the tenant JWKS (RS256, issuer `…/{tenant}/v2.0`, audience `MCP_AUTH_AUDIENCE`), and the caller's `azp`/`appid` must be in `MCP_ALLOWED_CLIENT_IDS` (the API's app id). | Only the API may call the server in Azure; nothing is exposed locally. |
| D8-8 | Contract fixtures now include `mcp_tools.json` (each tool's description, annotations, input and output schema, exported through an in-process MCP client). `api/tests/contract/test_mcp_tool_contract.py` checks the API's `ReportDocumentSpec` output fits the report tools' input schema and that the schema rejects what the API model rejects (`jsonschema`, pinned in the API's dev requirements; it was already installed through `mcp`). | Catches schema drift between the two projects without shared code. |
| D8-9 | Exit check: `mcp_server/scripts/sample_reports.py --out <folder>` runs two mirror queries through the tools and writes a PPTX and a PDF. Both were opened and checked: the PPTX exported to PNG through PowerPoint, the PDF rendered page by page. | Plan exit criterion. |
| D8-10 | Installing `pypdf` was refused by the permission policy, so PDF tests build with `compress=False` and search the raw bytes for the footer and method text on every page. | No new packages; the check still covers every page. |

**UI theme (user request 2026-12-03, for Phase 12):** white background with the purple-to-magenta palette of the image the user supplied (purple about `#7B2FA0` top, magenta about `#C0137A` bottom, a soft curved gradient). Approximate hex values were read from the image; replace them with exact brand values if they exist. To go into `ui/nl2sql_ui/theme.py` (plan_ui.md).

---

## 5. Open questions (for the Phase 0 checkpoint)

1. **Python is not installed.** Which version should I target? 3.12 is recommended for wide wheel availability (`chromadb`, `pyodbc`, `pyarrow`). Install it via `winget install Python.Python.3.12`, then I create `.venv` in the repo.
2. **C2:** OK to exclude the undocumented-type key columns (`*_KEY`, `*_ID`) from the allowlist and the mirror until the workbook arrives?
3. **C3:** OK to delete the empty placeholders `main.py`, `src/mcp/mcp.py`, `src/services/service.py`?
4. **C6 / C7:** OK to add the `ChatSession` and `ExportFile` tables (not in plan §9.3)?
5. **Workbook:** can you supply `Fabric_Tables_Definition.xlsx`? Without it, every curated view and procedure stays unusable (C14). It would go under `ontology/source/`, git-ignored.
6. **Confidentiality before any push:** the ontology names a real company in a view purpose. Should `Ontology/` and `Plan/` be committed to the GitHub repo, or kept out of it?
