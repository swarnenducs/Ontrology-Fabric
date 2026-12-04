# Changes required — `feat/conversation-followups`

> **Branch:** `feat/conversation-followups`  
> **Source plan:** [`Plan/nextphase_followups.md`](nextphase_followups.md)  
> **Purpose of this doc:** list *what* must change in this repo and *why*, before implementation.  
> **Status:** design / change list only — not implemented yet.

---

## 1. Why this work is required (and why it stays **limited**)

After a data answer, humans naturally ask **follow-ups on that turn / that result** — not a new free-form chatbot.

We **do not** open the product to “ask anything about the world.” We **do** support a **closed set** of conversation moves that refer to *this session’s* prior work:

| User says (examples) | Meaning | Handled as |
|---|---|---|
| **Why…?** / **How…?** / how did you get that | Explain method (objects, filters, formulas, as-of) | `explain_previous` |
| **How confident / sure** are you? | What the record supports (data mode, attempts, warnings) — not model vibes | `explain_previous` (focus: corrections / trace) |
| **Explain more** / go deeper on the last answer | Richer explanation from the **same** stored turn | `explain_previous` |
| **Over this data** — total, top N, which is highest, filter/sort, how many rows | Ops on the **already returned** table | `result_followup` |
| **Same for…** / break it down / only for agreement X | Change the last question and re-run | `refine_previous` |
| **Give me a presentation / PPT / PDF** on this | Existing export path | `export_ppt` / `export_pdf` (already built) |
| **Excel / download / CSV** over this data | Existing result download / export UX | UI downloads + stored `result_ref` (not a new chat intent) |
| **What can you do?** / what data do you have? | Capabilities + golden examples | `help` |

Today every one of those (except exports when forced from buttons) is often forced through **new ontology grounding**. If it isn’t a documented business term → `NOT_DOCUMENTED` + backlog — even when the answer is already in the turn log or result file.

Observed symptom: *“can you explain me how you achive the last response”* → backlog. The fix is for that **limited follow-up class**, phrased many ways — not unlimited Q&A.

| Gap today | Why a code change is needed |
|---|---|
| Router has no follow-up intents | Map why/how/explain-more/ops-on-result/refine/help to dedicated paths |
| Router lacks prior-turn context | “Last answer / this data / that table” need `build_turn_context` |
| NOT_DOCUMENTED catch-all | Follow-ups must leave the data path; backlog only for real undocumented *business* terms |
| No path answers from stored turns/results | explain / result ops / rewrite nodes |
| Weak UI affordances | “About this answer” + source tags (phase 8); PPT/Excel already partly covered |

---

## 2. Scope (in / out)

### In scope — **limited** follow-up intents (+ existing exports)

| Intent | User need (why / how / how much / explain more / this data) | Answer source | Runs SQL? |
|---|---|---|---|
| `explain_previous` | Why / how / confidence-from-record / explain more about the last answer | Stored turn record | No |
| `result_followup` | How much / which / top-N / totals / filters **on this result** | Stored `result_ref` (closed ops only) | No* |
| `refine_previous` | Same question with a change | Rewrite → normal data path | Yes |
| `help` | What can you ask / what data exists | Ontology + golden examples | No |
| `export_ppt` / `export_pdf` | “Give me a presentation” on session results | Existing report path | No (uses stored results) |
| Downloads (UI) | “Excel / CSV over this data” | Existing result download | No |

\*If the stored result is **truncated**, aggregates must **re-query** via `refine_previous` instead of computing on a preview.

### Explicitly **limited** (not general chat)

- Answers come only from **this session’s** stored turns / results / ontology help — not web knowledge, not “chat about anything.”
- `result_followup` ops are a **closed set** (top/bottom N, sum/avg/min/max/count, filter, sort, row_count, columns, lookup) — no free code, no free SQL on the file.
- `explain_previous` may only state facts present in the turn record (truthfulness check); no invented reasoning.
- “How confident” = what the **record** shows (local mirror vs Fabric, validation warnings, correction attempts) — not a fake probability score.

### Out of scope (this stage)

- Open-ended chat unrelated to Gold Layer / this session
- Cross-session “yesterday’s answer”
- Editing past answers
- Model-internals beyond the stored record
- Thinking-layer `QueryPlan` (Part A) — optional later; this stage uses grounding trace

---

## 3. Target workflow (required shape)

```text
manage_context → build_turn_context → intent_router
  ├── data_query / procedure_call / describe_object / exports / end_session  → (existing)
  ├── explain_previous → resolve_target_turn → explain_turn → log_turn
  ├── result_followup  → resolve_target_turn → result_followup
  │                         └─ not answerable / truncated aggregate → refine_previous
  ├── refine_previous  → resolve_target_turn → rewrite_standalone → data_query path
  └── help             → help_answer → log_turn
```

`resolve_target_turn` may **interrupt** (existing clarification UX) when the target turn is ambiguous.

---

## 4. File-level changes required

### 4.1 Prompts & router models — **required first**

**Prompt storage:** all prompts live as editable versioned markdown under `api/nl2sql_api/prompts/packs/*.md`, loaded through LangChain `ChatPromptTemplate` (`md_loader.py` + `prompt_registry.py`). Change text → bump `version` in front matter → `python -m nl2sql_api.prompts.prompt_registry --write`.

| Change | Path(s) | Why |
|---|---|---|
| External `.md` packs for every prompt (shared includes in `_shared/`) | `api/nl2sql_api/prompts/packs/` | Edit prompts without touching Python |
| Extend `Intent` / `IntentResult` with new intents + `target_ref`, `confidence`, optional `rewritten_question`, `focus` | `api/nl2sql_api/prompts/models.py` | Structured routing output the graph can branch on |
| Bump `INTENT_ROUTER_PROMPT` to **v2.1** in its `.md` pack | `packs/INTENT_ROUTER_PROMPT.md`, `prompt_versions.json` | Follow-ups + turn_context; without this, meta questions look like data concepts |
| Add `EXPLAIN_TURN_PROMPT`, `STANDALONE_REWRITE_PROMPT` as new `.md` packs | `packs/` + models | Explain must only rephrase template facts; refine must produce a standalone question |
| Keyword fast path (deterministic hint before / with LLM) | `graph/followup_routing.py` | Cheap, stable routing for “last response”, “show the sql”, “what can you do” |

### 4.2 Graph state, nodes, workflow — **core**

| Change | Path(s) | Why |
|---|---|---|
| New state fields: turn context, target turn, follow-up kind, rewritten question, explain focus | `api/nl2sql_api/graph/state.py` | Carry follow-up data across nodes and into `log_turn` |
| New node `build_turn_context` (last ≤3 turns from DB, ≤~600 tokens) | `nodes.py`, `workflow.py` | Router must know what “the last response” refers to after compaction/restart |
| New nodes: `resolve_target_turn`, `explain_turn`, `result_followup`, `rewrite_standalone`, `help_answer` | `nodes.py` | Separate answer paths that **never** call ontology retrieve / `describe_object` / SQL (except refine) |
| Extend `route_intent` + edges | `workflow.py` | Wire new intents into the graph |
| Progress labels for new nodes | `api/nl2sql_api/rest/routes_v1.py` (`STEP_LABELS`) | UI “Working…” steps stay meaningful |
| Reuse `interrupt(...)` for “Which answer do you mean?” | `nodes.clarify` pattern | Ambiguous “the revenue one” needs the same button UX as grounding clarifications |

### 4.3 Storage & history — **so explain survives restart**

| Change | Path(s) | Why |
|---|---|---|
| Persist everything `explain_turn` needs: grounding trace (or equivalent), clarifications, correction history — today much of this lives only in checkpoint / SSE | `ChatSessionLog` model + Alembic migration; `store.log_turn`; `history_service.turn` | Plan requires explain after compaction/restart (FU-07); GET turn today returns question/answer/calls but **not** SQL/trace |
| Nullable columns: `followup_kind`, `target_request_id`, `rewritten_question`, `explain_focus` (intent already exists) | `session_models.py` + migration | Auditability and UI source tags |
| Keep using `ResultStore.load(result_ref)` for result follow-ups | `graph/results.py` (already used by exports) | Same file exports use; no new storage engine |

### 4.4 Backlog hygiene — **required with router**

| Change | Path(s) | Why |
|---|---|---|
| Write `OntologyBacklog` **only** for real undocumented *data* terms on `data_query` / `refine_previous` | `nodes.respond_not_documented` + call sites | Stops meta questions polluting the backlog |
| Optional admin filter `suspected_meta=true` + one-off cleanup | `routes_admin.py` / script | Review rows already created by phrases like “last response” |

### 4.5 Result follow-up engine — **closed ops only**

| Change | Path(s) | Why |
|---|---|---|
| Implement closed ops on stored rows: top/bottom N, sum/avg/min/max/count, filter, sort, row_count, columns, lookup | new module under `api/nl2sql_api/` (e.g. `services/result_followup.py`) | Safe answers without free code or SQL |
| Truncation rule → fall through to refine | same + node | Aggregates on capped previews would be wrong |
| Preserve display semantics (ids, currency, percent) | formatting / column metadata | Match UI rules so identifiers are never summed |

### 4.6 API payload — **small, no new chat endpoints**

| Change | Path(s) | Why |
|---|---|---|
| Add `followup: {kind, target_request_id, rewritten_question?, source}` on `AnswerPayload` | `rest/schemas.py`, openapi fixtures | Clients can show source tags; still `POST …/messages` only |
| Enrich `GET …/turns/{id}` so explain and UI read the **same** record | `history_service.py`, schemas | Plan: API view and explanation must not diverge |

### 4.7 UI — **phase 8 (after graph works)**

| Change | Path(s) | Why |
|---|---|---|
| “About this answer” chip → sends explain with that turn as target | `ui/nl2sql_ui/app_gradio.py`, formatting | Avoids typing “explain the last response” |
| One-line source tag (“Explaining…”, “From previous result…”, “Re-ran as…”) | formatting / chat message metadata | Makes follow-up provenance visible |
| Clickable help example chips | UI | Plan §9 help output |
| Existing clarification buttons | already present | Target-turn disambiguation |

### 4.8 Tests & eval — **required to ship**

| Change | Path(s) | Why |
|---|---|---|
| Router unit/integration: observed message → `explain_previous` (FU-01) | `api/tests/…`, prompt samples | Locks the bug that started this work |
| `eval/followups/router_set.yml` (≥120 phrasings) (FU-02) | `eval/followups/` | Intent accuracy / false-positive bounds |
| Graph: 0 ontology/SQL on meta paths; 0 backlog rows (FU-03, FU-04) | `test_workflow_branches.py` etc. | Regression against backlog pollution |
| Truthfulness, focus, truncation, refine carry-over, help grounding (FU-05–FU-15) | integration + unit | Exit criteria in the plan |
| Validation plan section **FU** | `Plan/validation_plan.md` (or equivalent) | Make gates explicit for PR/REL |

---

## 5. Build order (implementation sequence)

Do **not** jump to UI first. Recommended order from the plan:

1. **`build_turn_context` + router v2.1** (intents, fast path, few-shots) — FU-01, FU-02  
2. **Backlog hygiene** — FU-04  
3. **`resolve_target_turn` + interrupt** — FU-08, FU-09  
4. **`explain_turn`** (templates → LLM rephrase → truthfulness) — FU-03, FU-05–07  
5. **`result_followup`** — FU-10–12  
6. **`rewrite_standalone` / refine wiring** — FU-13, FU-14  
7. **`help_answer`** — FU-15  
8. **API `followup` field, DB columns, UI chip/tags**  
9. **Azure pre-prod latency / REL gates** — FU-16  

---

## 6. Dependencies on current code (reuse, don’t reinvent)

| Existing piece | Reuse for |
|---|---|
| `interrupt` / `POST …/resume` / UI option buttons | Target-turn clarification |
| `ResultStore.load` (exports already use it) | Result follow-ups |
| `ChatSessionLog` + `history_service` | Turn context + explain source of truth (after enrichment) |
| `AnswerPayload` / SSE `answer` | Follow-up answers (same terminal event) |
| Forced export intents pattern | Optional: forced `explain_previous` from UI chip |

---

## 7. Risks / gaps to close during implementation

1. **Trace durability:** SSE/checkpoint hold grounding detail; DB turn row is thin. Explain-after-restart needs an explicit persist decision (JSON column vs richer columns).  
2. **Embedding match for “the revenue one”:** plan allows embedding + keyword; start with keyword/overlap if embeddings aren’t wired yet; add embeddings only if needed for FU-08.  
3. **False routing:** data questions must not become follow-ups (≤2% in FU-02) — keep few-shots balanced.  
4. **Part A QueryPlan:** optional; do not block this branch on `nextphase_improve.md`.

---

## 8. Exit criteria (when the branch is “done”)

- Observed message and router_set variants route to follow-up intents — **no** NOT_DOCUMENTED / backlog for them.  
- Explanations pass the truthfulness check and work after compaction/restart.  
- Result follow-ups never SQL on untruncated stored results; truncated aggregates re-query.  
- FU tests pass locally (PR); Azure REL items as listed in the plan.

---

## 9. Next step after this doc

Implement **step 1** on `feat/conversation-followups`: `build_turn_context` + router v2.1 + FU-01 tests, then continue down §5.
