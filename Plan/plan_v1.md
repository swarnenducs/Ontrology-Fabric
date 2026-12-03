# plan-NL-SQL.md — Cursor Implementation Blueprint (Fabric Gold Layer Ontology + FastMCP + LangGraph + SQLAlchemy + ChromaDB + PPT/PDF)

> **Revision 2.0** — re-based from the demo retail schema (`ord_hdr`, `cust_mst`, …) onto the
> **Fabric Gold Layer Enterprise Ontology v1.0** (agreements, customers, memberships, products, price lists,
> cost/COGS, claims, Clarivate market benchmark, CPQ and ML-pricing objects).
> Everything the system generates must follow the ontology's `evidence_policy`. If a concept cannot be
> grounded in a documented object, column, join, filter or formula, the system answers `NOT_DOCUMENTED`.

---

## 0. What changed from v1 (summary)

| Area | v1 (retail demo) | v2 (Fabric Gold Layer) |
|---|---|---|
| Environments | Local only (SQLite) | **One `APP_ENV` switch:** `local` → SQLite mirror of the 10 documented `dbo.*` tables with synthetic data; `azure` → **Microsoft Fabric SQL endpoint**. Same graph, prompts, ontology and tools in both |
| SQL dialect | SQLite | **T-SQL is the canonical generation dialect.** `sqlglot` transpiles to SQLite only for local runs |
| Ontology | Flat table → column YAML | Multi-section ontology: entities, condition types, relationships, canonical join paths, metrics, curated views, stored procedures, semantic rules, ambiguity resolution, examples, documented gaps |
| Retrieval | Top-k tables + 1-hop FK | **Typed retrieval** (entities / metrics / views / procedures / examples). Rules and condition codes are always injected, then join paths are expanded over the relationship graph |
| Guardrails | Regex read-only check | **AST-based validation** (`sqlglot`): read-only, object allowlist, column allowlist, semantic lints (ZBPR filter, category C, IS_CURRENT, etc.) |
| Intents | data_query, export_ppt, export_pdf, end_session | + **`procedure_call`** (CPQ / segmentation procs) and a **clarification** interrupt for ambiguous terms (price, revenue, customer role) |
| Answers | Business summary | Business summary + a **grounding trace** (objects, formulas, filters, as-of date) as the ontology requires ("expose the exact formula used") |

---

## 1. Objective & Architecture

Build a production-structured conversational NL-to-SQL and document-generation application over the Fabric Gold Layer:

- **Environment switch (`APP_ENV`):** the app is built and tested end-to-end with `APP_ENV=local`. Setting `APP_ENV=azure` points the same code at Fabric (see §1.1). Nothing above the SQL engine layer branches on environment, except availability flags for views and procedures.
- **`local`:** `data/gold_dbo.sqlite`, **attached as schema `dbo`** (`ATTACH DATABASE ... AS dbo`), so the generated `dbo.dim_customer` style names resolve unchanged. It holds the 10 documented base tables with synthetic data that follows condition-type semantics.
- **`azure`:** Microsoft Fabric Warehouse / Lakehouse SQL analytics endpoint, reached through SQLAlchemy `mssql+pyodbc` (ODBC Driver 18) with Entra ID authentication (interactive for a developer, service principal for deployed). Use a **read-only principal**.
- **Semantic layer:** `ontology/fabric_gold_ontology.yml` (the supplied ontology, extracted from the markdown) plus **overlays** for metadata the ontology lacks (view column lists, procedure signatures). Overlays are filled only from the workbook `Fabric_Tables_Definition.xlsx`.
- **Vector store:** ChromaDB (`data/chroma_ontology_db`) with one collection and a `doc_type` metadata field (`entity | metric | view | procedure | example | condition_type`). Embeddings come from `text-embedding-3-small` through Azure OpenAI.
- **Tool server (FastMCP):** `resolve_ontology`, `describe_object`, `validate_sql`, `execute_readonly_sql`, `execute_documented_procedure`, `generate_ppt_report`, `generate_pdf_report`.
- **Orchestrator (LangGraph):** intent routing → grounding → (clarify | NOT_DOCUMENTED | strategy) → SQL generation → static validation → execution → self-correction (3 attempts in total) → answer with grounding trace. Also covers the procedure, export and summary branches.
- **Context and session persistence:** one SQLAlchemy context store holds LangGraph checkpoints, the turn log and session summaries. It is `data/context_store.sqlite` with `APP_ENV=local` and **Azure SQL Database** with `APP_ENV=azure` (§9). The summaries now also record the objects used and the **NOT_DOCUMENTED requests**, which feed the ontology backlog.

### 1.1 Environment profiles (`src/config.py`)

| Component | `APP_ENV=local` | `APP_ENV=azure` |
|---|---|---|
| Gold data | `data/gold_dbo.sqlite` (synthetic, attached as `dbo`) | Fabric SQL endpoint (`FABRIC_SQL_ENDPOINT`, `FABRIC_DATABASE`) |
| SQL execution | T-SQL generated, then transpiled to SQLite by `sqlglot` | T-SQL executed as generated |
| Auth | none | Entra ID via `azure-identity` (`FABRIC_AUTH=interactive` or `service_principal`) |
| Curated views | Only those listed in `overlays/local_mirror.yml`; others fall back to base tables | All documented views |
| Stored procedures | `UNAVAILABLE_LOCALLY` | Allowlisted procedures with documented signatures |
| LLM + embeddings | `LLM_PROVIDER` (default `openai`, or `azure_openai`) | `azure_openai` |
| Context store (checkpoints, turn log, summaries, backlog) | `data/context_store.sqlite`, LangGraph `SqliteSaver` | **Azure SQL Database**, custom `MSSQLCheckpointSaver` (§9.2) |
| ChromaDB, exports | Local files under `data/` | Same local files (unchanged in this revision) |

Rules:
- `config.py` builds one `Settings` object. `engine.py` (Gold data), `src/db/context_engine.py` (context store), the LLM factory and the availability flags read from it, and **no other module checks `APP_ENV`**.
- In `azure` there are **two separate databases with separate identities**: Fabric is read-only for Gold data, and Azure SQL Database is read-write for conversation context. Never reuse one connection or principal for both.
- The **ontology, prompts, validator and graph are identical** in both environments, so a question that passes the golden eval locally exercises the same logic in Fabric.
- Embeddings must come from the **same model in both environments** (`text-embedding-3-small`). If the provider changes, re-run `index_ontology_chroma.py`, because vectors from different deployments should not be mixed in one collection.
- Startup check: in `azure`, open a connection and run `SELECT 1` plus the ontology drift check before accepting questions; in `local`, verify the mirror exists and is seeded.

---

## 2. Project Directory Structure

```text
nl-to-sql-fabric/
├── .env                                  # APP_ENV=local|azure, LLM keys, Fabric settings (azure only)
├── requirements.txt
├── plan-NL-SQL.md
├── ontology/
│   ├── fabric_gold_ontology.yml          # Supplied ontology (YAML block only)
│   ├── overlays/
│   │   ├── view_columns.yml              # Output columns per curated view (from workbook)
│   │   ├── procedure_signatures.yml      # Parameters + result sets per proc (from workbook)
│   │   └── local_mirror.yml              # Which objects exist in the SQLite mirror
│   └── source/
│       └── Fabric_Tables_Definition.xlsx # Evidence source (not committed if confidential)
├── data/
│   ├── gold_dbo.sqlite                   # Local mirror, attached as schema "dbo"
│   ├── context_store.sqlite
│   ├── chroma_ontology_db/
│   └── exports/
├── eval/
│   ├── golden_questions.yml              # NL question → expected objects / SQL / result checks
│   └── run_eval.py
├── scripts/
│   ├── extract_ontology_yaml.py          # Pulls the ```yaml block out of the .md into ontology/
│   ├── extract_workbook_overlays.py      # Workbook → overlays/*.yml (view cols, proc params)
│   ├── seed_gold_mirror.py               # Creates dbo.* tables in SQLite + synthetic data
│   ├── index_ontology_chroma.py          # Typed docs → ChromaDB
│   └── check_fabric_drift.py             # Compares ontology vs INFORMATION_SCHEMA (azure env)
└── src/
    ├── __init__.py
    ├── config.py                         # Settings (pydantic-settings), APP_ENV switch
    ├── ontology/
    │   ├── __init__.py
    │   ├── models.py                     # Pydantic models for every ontology section
    │   ├── loader.py                     # Load + merge overlays + integrity checks
    │   ├── graph.py                      # Relationship graph, join-path finder
    │   └── retriever.py                  # Chroma + synonym index + expansion
    ├── sql/
    │   ├── __init__.py
    │   ├── engine.py                     # get_engine(settings): local → SQLite mirror, azure → Fabric
    │   ├── dialect.py                    # T-SQL → SQLite transpile (sqlglot) + fixups
    │   └── validator.py                  # AST guardrails + ontology allowlists + semantic lints
    ├── api/
    │   ├── __init__.py
    │   ├── main.py                       # FastAPI app; mounts Gradio UI at /ui
    │   ├── auth.py                       # JWT validation + admin API key dependency
    │   ├── schemas.py                    # Pydantic request/response models
    │   ├── routes_sessions.py            # /v1 user endpoints
    │   └── routes_admin.py               # /admin endpoints
    ├── services/
    │   ├── chat_service.py
    │   ├── history_service.py
    │   └── context_service.py            # Token budget, compaction, summary triggers (§9.4)
    ├── db/
    │   ├── __init__.py
    │   ├── context_engine.py             # get_context_engine(settings): local → SQLite, azure → Azure SQL DB
    │   ├── session_models.py             # Portable SQLAlchemy models (SQLite + SQL Server)
    │   └── checkpointer.py               # get_checkpointer(settings): SqliteSaver | MSSQLCheckpointSaver
    ├── prompts/
    │   ├── __init__.py
    │   └── prompt_registry.py
    ├── mcp_server/
    │   ├── __init__.py
    │   └── server.py
    ├── graph/
    │   ├── __init__.py
    │   ├── state.py
    │   ├── nodes.py
    │   └── workflow.py
    └── app.py
migrations/                               # Alembic env + versions for the context store (both backends)
alembic.ini
```

---

## 3. Dependencies (`requirements.txt`)

```txt
langgraph>=1.0.0
langgraph-checkpoint-sqlite>=3.0.0  # local checkpointer
alembic>=1.13.0                  # context-store migrations (SQLite + Azure SQL DB)
langchain-openai>=0.3.0          # AzureChatOpenAI / AzureOpenAIEmbeddings
langchain-core>=0.3.0
fastmcp>=2.10.0
fastapi>=0.115.0                 # REST API for the UI and admin (§11a)
uvicorn[standard]>=0.30.0
pyjwt[crypto]>=2.9.0             # JWT validation (HS256 local, RS256 Entra ID via JWKS)
httpx>=0.27.0                    # UI → API client, API tests
tiktoken>=0.7.0                  # Token counting for context budget
pyarrow>=17.0.0                  # Result files (parquet) referenced from state
chromadb>=0.6.0
sqlalchemy>=2.0.35
pyodbc>=5.1.0                    # Fabric SQL endpoint + Azure SQL DB (needs ODBC Driver 18 for SQL Server)
azure-identity>=1.17.0           # Entra ID token / service principal auth
sqlglot>=25.0.0                  # T-SQL parsing, validation, transpile to SQLite
pyyaml>=6.0.2
pydantic>=2.10.0
pydantic-settings>=2.4.0
openpyxl>=3.1.5                  # Workbook → overlays
python-pptx>=1.0.2
reportlab>=4.2.5
faker>=33.0.0
python-dotenv>=1.0.1
pytest>=8.3.0
```

`.env` keys:
- Always: `APP_ENV` (`local` | `azure`), `LLM_PROVIDER` (`openai` | `azure_openai`), `QUERY_ROW_CAP=500`, `QUERY_TIMEOUT_S=60`
- `openai`: `OPENAI_API_KEY`, `OPENAI_CHAT_MODEL`, `OPENAI_EMBED_MODEL=text-embedding-3-small`
- `azure_openai`: `AZURE_OPENAI_ENDPOINT`, `AZURE_OPENAI_API_KEY`, `AZURE_OPENAI_CHAT_DEPLOYMENT`, `AZURE_OPENAI_EMBED_DEPLOYMENT`
- `azure` only, Gold data: `FABRIC_SQL_ENDPOINT`, `FABRIC_DATABASE`, `FABRIC_AUTH` (`interactive` | `service_principal`), `AZURE_CLIENT_ID`, `AZURE_TENANT_ID`, `AZURE_CLIENT_SECRET`
- `azure` only, context store: `CONTEXT_SQL_SERVER` (`<server>.database.windows.net`), `CONTEXT_SQL_DATABASE`, `CONTEXT_SQL_AUTH` (`interactive` | `service_principal` | `managed_identity`), `CONTEXT_CLIENT_ID` (if different from the Fabric principal)
- `local` only: `CONTEXT_DB_PATH=data/context_store.sqlite`

`pyodbc`, `azure-identity` and ODBC Driver 18 are needed only for `azure`. Import them lazily inside `engine.py`, `context_engine.py` and `checkpointer.py` so a local setup runs without the driver installed.

---

## 4. Ontology Ingestion & Integrity (`src/ontology/`)

### 4.1 Load
- `scripts/extract_ontology_yaml.py` copies the fenced ```` ```yaml ```` block from the supplied markdown into `ontology/fabric_gold_ontology.yml`.
- `models.py` defines Pydantic models: `Entity`, `Attribute`, `ConditionType`, `Relationship`, `CanonicalJoinPath`, `Metric`, `CuratedView`, `StoredProcedure`, `SemanticRule`, `AmbiguityRule`, `NLExample`.
- `loader.py` merges the overlays (`view_columns.yml`, `procedure_signatures.yml`, `local_mirror.yml`) and builds lookups:
  - `object_allowlist`: the 10 entity tables + all `curated_views` (case-preserving)
  - `column_allowlist[object] -> set[column]`: entity attributes, plus view columns **only when they appear in the overlay**
  - `synonym_index`: entity, attribute and term synonyms → canonical object/column (e.g. `"contract price"` → `fact_agreement_item.AGREEMENT_DERIVED_EA_AMOUNT`, `"COT"` → `dim_membership.MEM_CLASS_OF_TRADE`)
  - `condition_code_index`: `ZBPR/ZBGP/ZBDT/ZBCT/ZBRP/ZBTR/ZBIP/ZBBP` → meaning + entity + column

### 4.2 Integrity checks (run at startup and in CI; fail loudly)
1. Every `relationships[*].join_condition` column exists in the referenced entities' attributes.
2. Every view/procedure named in `metrics`, `natural_language_examples` and `semantic_rules` exists in `curated_views` / `stored_procedures`.
3. Every column named in a metric formula exists on the referenced entity.
4. No two objects collide case-insensitively in the SQLite mirror (Fabric is case-sensitive, SQLite is not).

> These checks already find real issues in the supplied v1.0 ontology. See **§13 Ontology issues to resolve**.

### 4.3 Relationship graph (`graph.py`)
- Nodes are entities and edges are `relationships`, carrying `join_condition`, `relationship_type` and any edge `filter` (e.g. `CONDITION_TYPE = 'ZBGP'` on AgreementItem→Membership).
- `find_join_path(entities)` returns, in order of preference:
  1. a **canonical_join_path** that covers the requested entities (with its filters), otherwise
  2. the shortest path over documented edges (BFS). Edge filters are carried along, and `many_to_many_bridge` / `logical_mapping` edges are flagged in the grounding trace.
- It never invents an edge. If two entities are not connected, the result is `NOT_DOCUMENTED: no documented join between X and Y`.

---

## 5. Local Mirror & Synthetic Data (`scripts/seed_gold_mirror.py`)

**Purpose:** fast development, deterministic tests and the golden-question eval without touching Fabric data.

### 5.1 Schema
Create exactly the 10 documented base tables in `gold_dbo.sqlite`, using the documented column names and datatypes mapped to SQLite affinities:

`dim_agreement_exception`, `dim_agreement_header`, `dim_agreement_partner`, `dim_customer`, `dim_membership`, `dim_product`, `dim_product_cost_cogs`, `dim_price_list`, `fact_agreement_item`, `fact_claims`, `gld_clarivate_usdrg_summary`.

- Generate the DDL **from the ontology** (`Entity.attributes`), not by hand, so the mirror cannot drift from the semantic layer.
- At connect time: `ATTACH DATABASE 'data/gold_dbo.sqlite' AS dbo;`
- Curated views and stored procedures are **not** mirrored by default (their bodies live in the workbook). `local_mirror.yml` lists which objects exist locally. A view is mirrored only after its documented definition has been ported and tested.

### 5.2 Synthetic data rules (`Faker.seed(42)`, `random.seed(42)`)
The data has to exercise the semantics, not just fill the columns:

| Table | Volume | Rules |
|---|---|---|
| `dim_product` | ~120 SKUs (+ ~20 historic SCD rows) | 4–5 franchises (`PROD_MAJOR_GRP_CD/DESC`) → group → subgroup → detail group; `PROD_ICC_CODE` populated for ~60% (benchmark mapping); `PROD_UOM`, `PROD_EACH_PER_UOM`; varied `PROD_REC_CREATION_DT` (new-launch scenarios); `IS_CURRENT` Y/N with effective dates |
| `dim_price_list` | 2 rows per SKU | `ZBIP` list price and `ZBBP` base price with `PROD_DERIVED_EA_*` populated; base < list |
| `dim_product_cost_cogs` | 2–3 valuation areas × 6 fiscal periods | `PROD_COST_DERIVED_EA` < base price; vary across periods so "latest" selection matters |
| `dim_customer` | ~300 (+ SCD history) | Includes trade orgs / GPOs as customer records (needed for trade-org enrichment); `CUSTOMER_NUM` zero-padded `varchar(10)` |
| `dim_membership` | ~600 | Customer → `TRADE_ORG`, `MEM_CLASS_OF_TRADE`, tier, effective dates; some expired / `IS_CURRENT='N'` |
| `dim_agreement_header` | ~60 (+ SCD history) | Valid ranges incl. **some expiring next quarter**; at least one `AGREEMENT_DESC = 'BASE LEVEL 6'` agreement |
| `fact_agreement_item` | per agreement: ZBPR × 10–40 SKUs, ZBGP × 1–3 trade orgs, ZBDT × 1–3 distributors, ZBCT × 1–2 COT, ZBRP × 1, ZBTR × 1 | ZBPR prices sit between cost and list, with a few deliberate outliers (anomaly tests); some rows `AGREEMENT_DEL_IND='X'`; ZBRP stored ×10 (ontology divides by 10.0) |
| `fact_claims` | ~25k lines over 18 months | `CLAIM_FINALISED_AGREEMENT` ∈ agreements, `CLAIM_PROD_NUM` ∈ that agreement's ZBPR SKUs (plus some off-contract SKUs); `CLAIM_POSTING_STATUS` mostly `'2'`; ~3% `CLAIM_CATEGORY='C'`; `CLAIM_SUB_TOTAL_2 ≈ qty_ea × agreement price` ± noise; `CLAIM_PLANT_ID` ∈ valuation areas; **latest `CLAIM_PRICING_DT` set ~45 days before today** to exercise the MAX-date anchor |
| `gld_clarivate_usdrg_summary` | monthly × ~80 competitor products | `PROD_ID` matches `dim_product.PROD_ICC_CODE` for mapped SKUs; multiple manufacturers; ASP = revenue / units |
| `dim_agreement_partner`, `dim_agreement_exception` | small | Valid partner functions / exceptions |

**Code values:** use only values whose meaning the ontology documents where the meaning drives logic (`'2'`, `'C'`, `'X'`, `'Y'`, condition types). Columns with undocumented codes (e.g. `AGREEMENT_RELEASE_STATUS`, `AGREEMENT_PARTNER_FUNCTION`) get opaque placeholder codes and are **never** given a meaning in prompts.

---

## 6. ChromaDB Indexing & Retrieval

### 6.1 Indexing (`scripts/index_ontology_chroma.py`)
One collection, `fabric_gold_ontology`, `metadata={"hnsw:space": "cosine"}`. One document per item:

| `doc_type` | Embedded text | Metadata (stored, not embedded) |
|---|---|---|
| `entity` | name, table, description, synonyms, attribute names + synonyms | YAML snippet, PK, business key, default_filter, related entities |
| `metric` | name, formula, description, filters | YAML snippet, entities touched, preferred_view / source_procedure |
| `view` | view name, purpose, category | YAML snippet, columns (from overlay, if present), `available_locally` |
| `procedure` | name, purpose | YAML snippet, parameters (from overlay, if present) |
| `example` | NL question | full mapping |
| `condition_type` | code + meaning | entity, column |

### 6.2 Retrieval (`retriever.py` → MCP `resolve_ontology`)
1. **Exact/synonym pass:** tokens matching `synonym_index` or condition codes (`ZBPR`, `COT`, `SKU`, `GPO`…) are pinned.
2. **Vector pass:** per-type top-k (entities 4, metrics 3, views 3, procedures 2, examples 2) with a similarity floor (start at 0.25 cosine distance and tune with the eval).
3. **Expansion:** pass the selected entities to `find_join_path`, and add the canonical join path and edge filters.
4. **Always injected (small, critical):** all `semantic_rules`, all `condition_types`, the relevant `ambiguity_resolution` blocks, and the `documented_gaps_and_cautions`.
5. Output: a `GroundingContext` (Pydantic) rendered to compact YAML for the prompt, plus a JSON copy kept in state for validation and the grounding trace.

---

## 7. Centralized Prompt Registry (`src/prompts/prompt_registry.py`)

All prompts are versioned and parameterized, and every LLM call uses **structured output** (Pydantic).

1. `INTENT_ROUTER_PROMPT` (v2.0) → `{intent: data_query | procedure_call | export_ppt | export_pdf | end_session}`. CPQ phrasing ("margin accretive", "walk-away price", "discount vs comparable deals", "target price / corridor") routes to `procedure_call`.
2. `GROUNDING_PROMPT` (v2.0) → `GroundingResult`:
   ```json
   {"status": "ok | needs_clarification | not_documented",
    "business_terms": [{"term": "price", "mapped_to": "agreement price (ZBPR)", "confidence": 0.8}],
    "clarifying_question": null,
    "not_documented_reason": null,
    "strategy": "curated_view | base_tables | procedure",
    "objects": ["dbo.fact_agreement_item", "dbo.dim_product"],
    "metrics": ["agreement_product_price_per_ea"],
    "rules_applied": ["AGREEMENT_PRICE", "CURRENT_DIMENSION_ROWS"]}
   ```
   Ambiguity triggers come straight from `ambiguity_resolution` (e.g. "price" with no qualifier, "net revenue", "customer" with no role).
3. `SQL_GENERATION_PROMPT` (v2.0): injects the `GroundingContext`, with these **dialect rules for T-SQL**: `TOP (n)` not `LIMIT`; always alias and **fully qualify every column** (`c.CUSTOMER_NUM`); use `dbo.` schema; no `SELECT *`; for latest-data windows compute the anchor in a CTE (`WITH anchor AS (SELECT MAX(CLAIM_PRICING_DT) AS as_of FROM dbo.fact_claims)`); for "latest cost", use `ROW_NUMBER() OVER (PARTITION BY PROD_NUM, PROD_VALUATION_AREA ORDER BY PROD_FISCAL_PERIOD DESC)` or `dbo.vw_product_cost_cogs`. Output: `{sql, objects_used, metrics_used, rules_applied, assumptions}`.
4. `SQL_CORRECTION_PROMPT` (v2.0): receives `failed_sql`, `validation_issues` **or** `db_error`, plus the `GroundingContext`. It must not introduce objects or columns outside the context.
5. `PROCEDURE_PARAM_PROMPT` (v1.0): extracts documented parameters (e.g. `AGREEMENT_NUM, NEW_FRANCHISE, NEW_COT, NEW_COMMITMENT` for `usp_CPQ_Prompt_MarginAccretive`) and lists the ones missing.
6. `ANSWER_SYNTHESIS_PROMPT` (v2.0): business summary plus a **grounding trace** block (objects, formula used, filters, as-of date, row count, caveats such as "view uses GETDATE() window").
7. `DOCUMENT_PLANNER_PROMPT` (v2.0): `ReportDocumentSpec` now includes a "Definitions & Method" section built from the grounding traces.
8. `SESSION_SUMMARY_PROMPT` (v2.0): questions, SQL/procs run, key findings, files, **objects used**, **NOT_DOCUMENTED requests** and **clarifications given** (these feed the ontology backlog).

---

## 8. SQL Validation Layer (`src/sql/validator.py`) — new

Every generated SQL passes through `validate_sql(sql, grounding)` **before** execution. Validation uses an AST from `sqlglot.parse_one(sql, read="tsql")`, not regex.

**Hard errors (block execution, go to correction):**
- The statement is not a single `SELECT` / `WITH … SELECT`; DML/DDL/`EXEC`/`INTO`/temp tables/multiple statements are blocked.
- A referenced table or view is not in `object_allowlist` (e.g. `dim_agreement_item`, `dim_class_of_trade`, flagged as gaps).
- A column is not in `column_allowlist[object]`, or a column is unqualified.
- A view column is used when the view has no documented column list (overlay missing).
- `fact_agreement_item` is used **without a `CONDITION_TYPE` predicate** (its meaning depends on condition type).
- `CLAIM_NET_PRICE` is used as the agreement price (rule `AGREEMENT_PRICE`).
- An aggregate appears in `WHERE` (e.g. a literal copy of the `last_12_months_revenue` filter).

**Warnings (allowed, surfaced in the grounding trace and used for self-review):**
- An `IS_CURRENT` dimension is joined without `IS_CURRENT = 'Y'` and the question did not ask for history.
- `CLAIM_SUB_TOTAL_2` is aggregated without `ISNULL(CLAIM_CATEGORY,'') <> 'C'` or without `CLAIM_POSTING_STATUS = '2'`.
- `fact_agreement_item` is used without `ISNULL(AGREEMENT_DEL_IND,'') <> 'X'`.
- A window uses `GETDATE()` where the selected metric documents the `MAX(CLAIM_PRICING_DT)` anchor.
- A key join compares columns with different documented types/lengths (e.g. `PROD_NUM` varchar(18) vs varchar(180)), so a `LOGICAL_KEYS` normalization may be needed.

**Execution limits:** inject `TOP (QUERY_ROW_CAP)` if missing; statement timeout; read-only connection.

**Dialect (`dialect.py`):** when `APP_ENV=local`, `sqlglot.transpile(sql, read="tsql", write="sqlite")`. Cover `ISNULL`, `DATEADD`, `TRY_CAST`, `TOP`, `NULLIF` and `PERCENTILE_CONT` in unit tests, and add small custom transforms where sqlglot output is wrong. Queries that need unsupported features (e.g. `PERCENTILE_CONT … WITHIN GROUP`) return `LOCAL_UNSUPPORTED` with a note to run with `APP_ENV=azure`.

---

## 9. Context & Session Store (SQLite locally, Azure SQL Database in Azure)

### 9.1 Engine (`src/db/context_engine.py`)
- `local`: `sqlite:///data/context_store.sqlite`, WAL mode (`PRAGMA journal_mode=WAL`) so the MCP server and the graph can write concurrently.
- `azure`: `mssql+pyodbc` to Azure SQL Database with an Entra ID access token from `azure-identity` (passed through `attrs_before` / `SQL_COPT_SS_ACCESS_TOKEN`), `Encrypt=yes`, `pool_pre_ping=True`, `pool_recycle` below the token lifetime so expired tokens are refreshed, and retry on transient errors (Azure SQL can return transient connection errors, e.g. during failover or serverless resume).
- Principal: a dedicated identity with `db_datareader` + `db_datawriter` on the context database only. Schema changes run through Alembic under a separate admin identity, not the app identity.

### 9.2 LangGraph checkpointer (`src/db/checkpointer.py`)
- `local`: `SqliteSaver` from `langgraph-checkpoint-sqlite` (unchanged).
- `azure`: LangGraph ships official SQLite and Postgres savers but **no SQL Server saver**, so implement `MSSQLCheckpointSaver(BaseCheckpointSaver)`:
  - Tables `lg_checkpoints` (`thread_id`, `checkpoint_ns`, `checkpoint_id`, `parent_checkpoint_id`, `type`, `checkpoint VARBINARY(MAX)`, `metadata NVARCHAR(MAX)`, `created_at`; PK `(thread_id, checkpoint_ns, checkpoint_id)`) and `lg_checkpoint_writes` (`thread_id`, `checkpoint_ns`, `checkpoint_id`, `task_id`, `idx`, `channel`, `type`, `value VARBINARY(MAX)`; PK over the first five), modelled on the SQLite saver's schema.
  - Implement `get_tuple`, `list`, `put`, `put_writes` (and the async variants if the app runs async), using the saver's own `serde` for serialization. Use `MERGE` (or delete+insert in one transaction) for upserts.
  - Keep the tables in the Alembic migrations, not created at runtime.
  - **Contract test:** run the same test suite against `SqliteSaver` and `MSSQLCheckpointSaver` (put/get/list, pending writes, `interrupt()` → resume on the same `thread_id`), so the two backends behave identically.
- If you'd rather not maintain a custom saver, the alternative is Azure Database for PostgreSQL with the official `PostgresSaver`. The plan assumes Azure SQL Database as decided.

### 9.3 Models (`src/db/session_models.py`) — portable across both backends
Write the models once and keep them dialect-neutral:
- Give every indexed string an explicit length (`String(64)` for `session_id` / `request_id`), because SQL Server index keys are limited to 900 bytes and `NVARCHAR(MAX)` cannot be indexed.
- Use `sa.JSON` for JSON columns (stored as JSON text in SQLite and `NVARCHAR(MAX)` in SQL Server); don't rely on JSON operators in queries.
- Use `DateTime(timezone=True)` with UTC values, and `Text` / `UnicodeText` for prompts, SQL and summaries.
- Generate the schema only through Alembic, with `render_as_batch=True` so SQLite migrations work too.

Tables:

- `ChatSessionLog`: `id`, `user_id` (String(128), indexed), `session_id`, `title` (String(200), set from the first prompt), `request_id`, `user_prompt`, `intent`, `grounding_status`, `strategy`, `objects_used` (JSON), `metrics_used` (JSON), `generated_sql`, `answer_text`, `result_ref`, `dialect`, `app_env`, `validation_issues` (JSON), `attempt_count`, `row_count`, `as_of_date`, `latency_ms`, `created_at`.
- `SessionSummary`: `id`, `user_id` (indexed with `last_activity_at`), `session_id` (unique), `title`, `request_id`, `summary_text`, `key_metrics_json`, `objects_used`, `not_documented_requests` (JSON), `clarifications` (JSON), `files_generated` (JSON), `created_at`, `updated_at`.
- `SessionSummary` also gets `status` (`pending | done | failed`), `attempts`, `covered_through_request_id`, `trigger` (`end | new_session | idle`).
- `ContextSnapshot`: see §9.4.
- `ApiAuditLog`: `id`, `actor` (user_id or `admin-key:<key_id>`), `method`, `path`, `status_code`, `session_id`, `created_at` (no request bodies).
- `AnswerFeedback` (for the UI, see `plan_ui.md`): `id`, `user_id`, `session_id`, `request_id`, `rating`, `comment`, `created_at`.
- `OntologyBacklog` (new): `id`, `session_id`, `requested_concept`, `reason`, `suggested_object`, `created_at`. Filled from NOT_DOCUMENTED responses so the data team can extend the workbook or ontology.

---

### 9.4 Context window management & summary triggers (`src/services/context_service.py`)

**Budget.** `CONTEXT_MAX_TOKENS` (default 16000) is the budget for conversation history sent to the LLM, excluding the ontology context and the current question. Tokens are counted with `tiktoken` for the chat model's encoding.

**`manage_context` node** (runs first on every turn):
1. Count tokens of `running_summary` + `messages`, and store the count in `context_tokens`.
2. If `context_tokens > CONTEXT_COMPACT_AT` (default 75% of the budget), run **`compact_context`**:
   - Keep the last `CONTEXT_KEEP_TURNS` (default 4) user/assistant turns verbatim.
   - Summarize the older turns, together with the previous `running_summary`, using `CONTEXT_COMPACTION_PROMPT`. It must keep: questions asked, objects/metrics used, filters and **clarifications the user gave** (e.g. "price = agreement price"), key numbers with their as-of dates, files generated, and open threads.
   - Replace those messages with the new `running_summary` (LangGraph `RemoveMessage` on the dropped ids) and increment `compaction_count`.
   - Save a `ContextSnapshot` row (`id`, `user_id`, `session_id`, `version`, `summary_text`, `tokens_before`, `tokens_after`, `covered_through_request_id`, `created_at`).
3. Never compact while the graph is paused at an `interrupt()` (a pending clarification or parameter request). Compact on the next turn instead.
4. `turn_results` references are never removed by compaction, so "export these results" still works afterwards.
5. If the compaction LLM call fails, fall back to truncation (drop the oldest turns beyond the budget, keep the existing `running_summary`), log it, and retry compaction on the next turn. A turn never fails because compaction failed.

**Final session summary triggers.** The final `SessionSummary` (one per session) is produced by `summarize_session`, which reads the latest `ContextSnapshot` plus the turns after it, so content from before a compaction is not lost. It runs when:

| Trigger | Where | Behaviour |
|---|---|---|
| **Session end** | `end_session` intent, `POST /v1/sessions/{id}/end`, UI "End session" | Synchronous; the response returns the summary |
| **New session started** | `POST /v1/sessions` when the user has other sessions with turns and no final summary | Background job for each such session; the new session is created immediately |
| **Context size increased** | `manage_context` → `compact_context` | Produces a **rolling** `ContextSnapshot`, not the final summary. The history sidebar shows the latest snapshot as a provisional summary until the session ends |
| **Idle timeout** (optional) | Scheduler, `SESSION_IDLE_SUMMARY_MIN` (default 60) | Same as "new session started" for sessions idle that long |

**Rules for summaries**
- **Idempotent:** keyed by `(session_id, covered_through_request_id)`. Repeated triggers (double click, retry) do not create duplicates. A later trigger with newer turns updates the final summary (`updated_at`).
- **Status tracked:** `SessionSummary.status` = `pending | done | failed`, with `attempts`. A failed LLM call retries up to 3 times with backoff, and the session stays listed as "summary pending" instead of disappearing.
- **No new facts:** numbers in a summary must come from logged answers. The validation plan checks this automatically.
- **No raw result rows** in summaries or snapshots, only aggregates mentioned in answers.
- Sessions with no turns get no summary.

**Concurrency.** One turn per session at a time: a per-session lock (row lock on the session record in Azure SQL, `BEGIN IMMEDIATE` in SQLite). A second concurrent request on the same session gets `409 Conflict`.

---

## 10. FastMCP Server Tools (`src/mcp_server/server.py`)

`FastMCP("FabricGoldNL2SQL")`:

1. `resolve_ontology(question: str) -> dict`: the `GroundingContext` from §6.2.
2. `describe_object(name: str) -> dict`: the ontology entry for an entity, view, metric, procedure or condition code (for "what does ZBGP mean?" type questions; answered from the ontology, no SQL).
3. `validate_sql(sql: str, grounding: dict) -> dict`: `{"errors": [...], "warnings": [...]}`.
4. `execute_readonly_sql(sql: str) -> dict`: validates again (defense in depth), transpiles if in local env, executes, and returns `{"status", "columns", "rows", "row_count", "truncated", "as_of", "error"}`.
5. `execute_documented_procedure(procedure: str, params: dict) -> dict`: allowlisted to `stored_procedures`. Parameters are bound (never string-concatenated) and **only accepted if the signature is in `procedure_signatures.yml`**. Available only with `APP_ENV=azure`; with `APP_ENV=local` it returns `UNAVAILABLE_LOCALLY`. Multiple result sets are returned as a list.
6. `generate_ppt_report(spec: ReportDocumentSpec) -> str`
7. `generate_pdf_report(spec: ReportDocumentSpec) -> str`

Both report tools add a final **"Definitions & Method"** slide/page (objects, formulas, filters, as-of date, data mode). Real Gold Layer pricing data is commercially sensitive, so put a confidentiality footer on every page.

---

## 11. LangGraph Workflow (`src/graph/workflow.py`)

```text
[START]
  │
  ▼
[manage_context]  (token check → compact_context if over budget, §9.4)
  │
  ▼
[intent_router]
  ├── "data_query" ──► [ground_question] ──┬── needs_clarification ──► [clarify (interrupt)] ──► [ground_question]
  │                                        ├── not_documented ──────► [respond_not_documented] ──► [log_turn] ──► [END]
  │                                        └── ok
  │                                             ▼
  │                                     [plan_strategy]  (curated_view | base_tables | procedure → jump to proc branch)
  │                                             ▼
  │                                     [generate_sql] ◄──────────────────────────┐
  │                                             ▼                                 │ errors & attempts < 3
  │                                     [validate_sql] ── errors ─► [correct_sql] ─┤
  │                                             ▼ ok                              │
  │                                     [execute_sql] ── db_error ─► [correct_sql]┘
  │                                             ▼ success           (attempts ≥ 3 ─► [respond_failure])
  │                                     [format_answer + grounding_trace] ──► [log_turn] ──► [END]
  │
  ├── "procedure_call" ──► [ground_question] ──► [collect_params] ──(missing)──► [clarify (interrupt)]
  │                                                     ▼ complete
  │                                             [execute_procedure] ──► [format_answer] ──► [log_turn] ──► [END]
  │
  ├── "export_ppt" ──► [plan_document] ──► [call_ppt_mcp] ──► [END]
  ├── "export_pdf" ──► [plan_document] ──► [call_pdf_mcp] ──► [END]
  └── "end_session" ─► [summarize_session] ──► [save_summary + backlog] ──► [END]
```

**State (`state.py`):** `messages`, `running_summary`, `context_tokens`, `compaction_count`, `question`, `intent`, `grounding: GroundingResult`, `context: GroundingContext`, `strategy`, `sql`, `validation: ValidationResult`, `db_error`, `attempts`, `result: QueryResult`, `answer`, `grounding_trace`, `turn_results` (for exports; **references** to `ChatSessionLog.request_id` + stored result files, never raw rows), `clarifications`, `not_documented`.

**Notes**
- `clarify` uses LangGraph `interrupt()` and resumes on the same `thread_id` through the environment's checkpointer (`SqliteSaver` locally, `MSSQLCheckpointSaver` on Azure SQL Database).
- The **attempt counter is shared** between validation and DB errors (3 attempts in total).
- `plan_strategy` follows the ontology's preference: a curated view when the question matches its documented purpose **and** the view's columns are documented **and** it is available in the current `APP_ENV`; otherwise base tables plus canonical join paths.
- Large results: the LLM sees the column list, the first 50 rows and simple aggregates. Exports use the full (capped) result, which is saved to `data/results/<session_id>/<request_id>.parquet` (Blob Storage in `azure` if more than one instance) and referenced from state, so checkpoints stay small.

---

## 11a. REST API (`src/api/`) — FastAPI

The UI and any other client go through this API. It wraps the same services the graph uses. Gradio is mounted in the same process at `/ui` (`gr.mount_gradio_app`), and the UI calls the API with the user's token.

### Authentication

| Caller | Mechanism | `APP_ENV=local` | `APP_ENV=azure` |
|---|---|---|---|
| End user (UI, `/v1/*`) | `Authorization: Bearer <JWT>` | HS256 tokens signed with `JWT_DEV_SECRET`, issued by `POST /auth/dev-token` (exists **only** in `local`) | **Entra ID** access tokens (RS256). Validate the signature against the tenant JWKS (cached), plus `iss`, `aud` (the API's app ID URI), `exp`/`nbf` (60 s leeway) and `tid`. `user_id` = `oid` claim |
| Admin (`/admin/*`) | `X-Admin-API-Key` header **and** a JWT with the `Admin` app role | Key from `.env` | Key from Key Vault + Entra app role `Admin` |

Admin key rules:
- Stored only as a SHA-256 hash (`ADMIN_API_KEY_HASHES`, comma-separated so two keys can be valid during rotation).
- Compared in constant time (`hmac.compare_digest`).
- Each key has a `key_id`, which is what the audit log records. The key itself is never logged and never accepted in a query string.
- The admin key **does not** work on `/v1/*` user endpoints, and a user JWT alone never reaches `/admin/*`.

Every request is written to `ApiAuditLog`. Error responses share one shape, `{"error": {"code", "message", "request_id"}}`, and never expose stack traces or SQL errors to non-admin callers.

### User endpoints (`/v1`, JWT)

| Method & path | Purpose |
|---|---|
| `GET /v1/me` | Caller identity, environment, feature flags (procedures available?) |
| `POST /v1/sessions` | Create a session; triggers background summaries of the caller's unsummarised sessions |
| `GET /v1/sessions?q=&page=&page_size=` | History list (title, dates, turn count, summary status, provisional-summary flag) |
| `GET /v1/sessions/{id}` | Session detail: final summary or latest snapshot, objects used, files |
| `GET /v1/sessions/{id}/messages` | Messages from the checkpointer, for Resume |
| `POST /v1/sessions/{id}/messages` | Send a turn. **Server-Sent Events** stream: `progress`, `clarification`, `answer`, `not_documented`, `error`, `done` |
| `POST /v1/sessions/{id}/resume` | Answer a pending clarification or parameter request (`Command(resume=...)`) |
| `GET /v1/sessions/{id}/context` | `context_tokens`, budget, `compaction_count`, last snapshot time (for the UI context meter) |
| `POST /v1/sessions/{id}/end` | End the session and return the final summary |
| `POST /v1/sessions/{id}/exports` | `{format: "pptx" or "pdf", request_ids?: [...]}` → file metadata |
| `GET /v1/exports/{file_id}` | Download (owner only; streamed) |
| `POST /v1/sessions/{id}/feedback` | 👍/👎 + comment for a `request_id` |
| `DELETE /v1/sessions/{id}` | Soft-delete own session (hidden from history; purged by retention) |

Ownership: every `{id}` is checked against the token's `user_id`. Another user's session returns **404** (not 403), so session ids cannot be probed.

### Admin endpoints (`/admin`, admin key + Admin role)

| Method & path | Purpose |
|---|---|
| `GET /admin/health/deep` | Fabric/mirror, context DB, Chroma, LLM reachability |
| `GET /admin/config` | Environment, versions, prompt versions, ontology version (no secrets) |
| `GET /admin/ontology/integrity` | Run the §4.2 checks |
| `POST /admin/ontology/reindex` | Rebuild the Chroma index |
| `GET /admin/backlog` · `PATCH /admin/backlog/{id}` | NOT_DOCUMENTED backlog triage |
| `GET /admin/feedback` | Answer ratings |
| `GET /admin/sessions?user_id=` | Session metadata for support/audit (summaries only, no result rows) |
| `POST /admin/summaries/retry` | Re-run `failed`/`pending` summaries |
| `POST /admin/retention/purge` | Apply retention (checkpoints, snapshots, result files) |
| `POST /admin/eval/run` | Run the golden eval and return metrics |

### Public endpoints
`GET /health` (liveness) and `GET /ready` (DB + index checks, no details). Nothing else is unauthenticated.

### Other controls
- Rate limit per `user_id` on `POST .../messages` (e.g. 20/min) and per admin key.
- CORS: the UI's own origin only.
- OpenAPI docs (`/docs`) enabled in `local`, admin-only in `azure`.
- `.env` additions: `JWT_DEV_SECRET`, `ENTRA_TENANT_ID`, `API_AUDIENCE`, `ADMIN_API_KEY_HASHES`, `CONTEXT_MAX_TOKENS`, `CONTEXT_COMPACT_AT`, `CONTEXT_KEEP_TURNS`, `SESSION_IDLE_SUMMARY_MIN`.


---

## 12. Step-by-Step Cursor Execution Sequence

1. **Scaffold & install:** create the tree and venv, install requirements, and install ODBC Driver 18 (needed only for azure env).
2. **Ontology in:** run `extract_ontology_yaml.py`; implement `models.py` + `loader.py`; **run the integrity checks** and record their findings (§13).
3. **Overlays:** run `extract_workbook_overlays.py` against `Fabric_Tables_Definition.xlsx` to populate `view_columns.yml` and `procedure_signatures.yml`. If the workbook is not available yet, leave them empty; views then fall back to base tables and procedures report NOT_DOCUMENTED.
4. **Local mirror:** implement `seed_gold_mirror.py` (DDL generated from the ontology) and verify the row counts and semantic invariants (every ZBPR SKU exists in `dim_product`, claims reference real agreements, category C present, etc.).
5. **SQL layer:** `engine.py` (`local`: SQLite with `ATTACH … AS dbo`; `azure`: `mssql+pyodbc` + azure-identity token), `dialect.py`, `validator.py`, with unit tests for each hard error and warning.
6. **Index ontology:** run `index_ontology_chroma.py`; implement `retriever.py` + `graph.py`; unit-test `find_join_path` on the four canonical paths.
7. **Prompts + context store:** `prompt_registry.py`, `session_models.py`, `context_engine.py`, Alembic migrations; run `alembic upgrade head` against SQLite. Implement `MSSQLCheckpointSaver` and its contract test now, but run it against Azure SQL Database only when switching to `azure`.
8. **FastMCP server:** the 7 tools.
9. **LangGraph:** `state.py`, `nodes.py`, `workflow.py`, compiled with `get_checkpointer(settings)` and the interrupts.
10. **Golden eval (`eval/golden_questions.yml`)**: build and pass it with `APP_ENV=local` first, then switch to `APP_ENV=azure` and re-run against Fabric. Expect result values to differ (synthetic vs real data); objects used, filters and grounding status should match:

| # | Question | Expected behaviour |
|---|---|---|
| 1 | "What is the agreement price for each product on agreement 0000012345?" | `fact_agreement_item`, `CONDITION_TYPE='ZBPR'`, `AGREEMENT_DERIVED_EA_AMOUNT` |
| 2 | "What was revenue in the last 12 months by agreement and product?" | `SUM(CLAIM_SUB_TOTAL_2)`, status `'2'`, excludes `'C'`, MAX-date anchor CTE |
| 3 | "Which end customers are covered by agreement X?" | ZBGP → `dim_membership.TRADE_ORG` → `dim_customer`, IS_CURRENT on both |
| 4 | "Gross margin % by franchise for the last 12 months" | claims × latest cost by product + plant, grouped by `PROD_MAJOR_GRP_DESC` |
| 5 | "How deep are discounts vs list by customer and product?" | `vw_discount_behaviour_agent` in azure env / ZBIP list vs realized ASP in local env; tiers Deep/High/Moderate/Low |
| 6 | "Compare our product ASP with competitor ASP" | `PROD_ICC_CODE = gld_clarivate_usdrg_summary.PROD_ID` (logical mapping, flagged) |
| 7 | "What are the rebate and admin fee on agreement X?" | ZBRP `/10.0`, ZBTR, deletion indicator excluded |
| 8 | "Which contracts expire next quarter?" | `vw_contracts_expiring_next_quarter` (azure env) / header `AGREEMENT_VALID_TO_DT` + IS_CURRENT (local env) |
| 9 | "Is this deal margin accretive?" | `procedure_call` → asks for missing `NEW_FRANCHISE/NEW_COT/NEW_COMMITMENT` → `usp_CPQ_Prompt_MarginAccretive` |
| 10 | "What's the price of SKU 12345?" | **clarify**: agreement / realized / list / base / Base-6 |
| 11 | "Show churn rate by sales rep" | **NOT_DOCUMENTED** + backlog row, no SQL |
| 12 | "Join claims to dim_agreement_item" | **NOT_DOCUMENTED** (documented gap) |
| 13 | "What does ZBGP mean?" | `describe_object`, no SQL |
| 14 | "Export these results to PowerPoint and PDF" | Files include the Definitions & Method page |
| 15 | "End session" | `session_summaries` row + backlog rows |

Metrics: grounding accuracy (expected objects ⊆ used), execution success, result match against hand-written reference SQL on the mirror, clarification precision (the bot asks when it should and only then), NOT_DOCUMENTED precision/recall, average attempts.

---

## 13. Ontology issues to resolve (found while re-planning)

These came out of checking the supplied ontology against its own `evidence_policy`. The §4.2 integrity checks will catch the first four automatically.

1. **Undocumented view in an example.** `natural_language_examples` maps "Are we pricing consistently by customer type?" to `dbo.vw_customer_type_price_consistency_agent`, which is **not** in `curated_views`. Either add the view (with its workbook evidence) or remove the example. As written, the example would teach the model to hallucinate.
2. **View columns not documented.** Curated views list only a `purpose`. Columns such as `PRODUCT_FAMILY_NAME` and `ACCOUNT_FAMILY_SHARE_PCT` appear only inside examples. Without `view_columns.yml` the validator cannot allow view queries safely.
3. **Procedure signatures not documented** except `usp_CPQ_Prompt_MarginAccretive` inputs/outputs. The other procedures stay NOT_DOCUMENTED for execution until their signatures are added.
4. **Case-only name collision / possible truncation.** `vw_AgentView_ComplianceShortfall_ByProduct` and `vw_agentview_compliance_shortfall_byproduct` differ only by case (distinct in Fabric with a case-sensitive collation, colliding in SQLite and confusing for an LLM). `vw_AgentView_ComplianceShortfall_PriceOffse` looks truncated. Confirm the exact names in Fabric.
5. **Non-executable metric filter.** `last_12_months_revenue.filter` puts `MAX(CLAIM_PRICING_DT)` in a row filter, which is invalid in `WHERE`. Store metrics as **SQL templates with an anchor CTE** (add a `sql_template` field) rather than free-text filters.
6. **Key type inconsistencies.** `AGREEMENT_NUM` is `bigint` in `dim_agreement_exception` but `varchar(10)` elsewhere; `PROD_NUM` is `varchar(180)` / `(18)` / `(50)` across tables; `PROD_STANDARD_PRICE` / `PROD_MOVING_AVG_PRICE` are `varchar(50)`. Record the documented normalization (TRIM / leading zeros / TRY_CAST) per join in the ontology so `LOGICAL_KEYS` becomes deterministic instead of left to judgement.
7. **SCD fan-out.** `Product` has `IS_CURRENT` but no `default_filter` (unlike Agreement/Customer/Membership), so claim→product joins can fan out across history rows. Add `default_filter: "IS_CURRENT = 'Y'"` if the workbook supports it.
8. **Undocumented code meanings.** `CLAIM_POSTING_STATUS` values other than `'2'`, `AGREEMENT_RELEASE_STATUS`, `AGREEMENT_PARTNER_FUNCTION`, `MEM_TYPE` and `MEM_TIER` have no meanings. The bot must answer NOT_DOCUMENTED if asked what they mean, and that is the intended behaviour.

---

## 14. Production notes

- **Data handling:** only schema and ontology text go into embeddings. Result rows go to the LLM only for answer synthesis and only through the in-tenant Azure OpenAI deployment. Do not log full result sets, only row counts and the SQL.
- **Least privilege:** Fabric principal with read access to `dbo` and `ml_pricing` objects plus EXECUTE on the allowlisted procedures only. Context-store principal with read/write on the Azure SQL context database only.
- **Context retention:** the context store holds user prompts, generated SQL and summaries (and checkpoints can contain result rows held in graph state). Set a retention job (e.g. purge checkpoints older than N days, keep summaries) and enable Azure SQL auditing.
- **Drift:** `check_fabric_drift.py` compares the ontology with `INFORMATION_SCHEMA.COLUMNS` in Fabric and reports mismatches. It never auto-adds to the ontology, because the evidence still has to come from the workbook.
- **Time semantics:** each answer states its as-of date (claims MAX date or GETDATE) so users don't compare windows anchored differently.
