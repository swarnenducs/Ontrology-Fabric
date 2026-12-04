# nextphase_followups.md — Next Stage: Conversation-Aware Follow-ups ("explain / ask about / refine the previous answer")

> **Status:** next stage. Not part of the current build in `plan.md`, `plan_ui.md`, `validation_plan.md` or `execution_prompt.md`. Independent of `nextphase_improve.md` (Part A thinking layer, Part B guardrails), but it uses Part A's stored query plan when that exists (§12).
> **Goal:** users can ask about earlier turns: how an answer was produced, questions about a result already returned, refinements of the previous question, and what the assistant can do. These get correct answers **from stored turn data** instead of being misread as data concepts and refused as NOT_DOCUMENTED.

---

## 1. Problem (observed)

Observed turn log for the message *"can you explain me how you achive the last response"*:

| Step | What happened |
|---|---|
| `GET …/turns/60386d0e…` | UI fetched the previous turn's stored details (200, ~55 ms), unrelated to answering |
| `llm/INTENT_ROUTER_PROMPT` (~1.9 s) | Router had no conversational intent, so it sent the message to grounding as a data question |
| `mcp/describe_object` ×5 | Ontology lookups for a meta-question; nothing matched |
| `turn/outcome → not_documented` | Refused and **logged to the ontology backlog** |
| `ui/respond` | User saw a NOT_DOCUMENTED notice |

**Root causes**
1. The router's intents only cover data work (`data_query`, `procedure_call`, exports, `end_session`). There is no intent for questions *about the conversation*.
2. The router sees only the current message, not what the previous turn was, so "the last response" has no referent.
3. NOT_DOCUMENTED is the fallback for anything grounding can't map, so meta-questions pollute the backlog.
4. Turn details exist (`GET /turns/{request_id}`, `ChatSessionLog`), but the graph has no path that uses them to answer.

---

## 2. Scope: four follow-up kinds

| Intent | User asks | Answered from | New SQL? | Example |
|---|---|---|---|---|
| `explain_previous` | How an answer was produced | Stored turn record (trace, objects, formulas, filters, as-of, rows, SQL, corrections, clarifications) | No | "How did you get the last answer?" · "Which filters did you use?" · "Show me the SQL" · "Why is category C excluded?" |
| `result_followup` | Something already in a returned result | Stored result file (`result_ref`) | No (fixed operations on the stored result) | "Which agreement is highest in that table?" · "What's the total?" · "How many rows?" · "Only show the top 5" |
| `refine_previous` | A variation of the previous question | Previous question + grounding/plan, rewritten into a standalone question | Yes (normal data path) | "Same for last quarter" · "Break it down by franchise" · "Only for agreement 0000045012" |
| `help` | Capabilities and available data | Ontology summary + golden example questions | No | "What can you do?" · "What data do you have?" · "Which questions can I ask?" |

Out of scope for this stage: comparing two arbitrary past sessions, editing a past answer, and explaining model internals beyond the stored record.

---

## 3. Workflow changes (`src/graph/workflow.py`)

```text
[manage_context] → [build_turn_context] → [intent_router]
                                              ├── data_query ───────► (existing path)
                                              ├── procedure_call ───► (existing path)
                                              ├── explain_previous ─► [resolve_target_turn] → [explain_turn] → [log_turn] → END
                                              ├── result_followup ──► [resolve_target_turn] → [result_followup] ─┬─► [log_turn] → END
                                              │                                                                  └─ not answerable from stored result ─► [refine_previous]
                                              ├── refine_previous ──► [resolve_target_turn] → [rewrite_standalone] → (existing data_query path)
                                              ├── help ─────────────► [help_answer] → [log_turn] → END
                                              ├── export_ppt / export_pdf / end_session (existing)
```

- `resolve_target_turn` may **interrupt** to ask which turn is meant when it's ambiguous (§5).
- `explain_previous`, `result_followup` and `help` never call ontology retrieval or `describe_object`, never execute SQL and never write to `OntologyBacklog`.

---

## 4. Previous-turn context for the router (`build_turn_context`)

A compact, deterministic summary of the **last 3 turns** of this session, built from `ChatSessionLog` (not from LLM memory, so it survives compaction and restarts):

```json
{
  "turns": [
    {"ref": "T-1", "request_id": "60386d0e…", "question": "Revenue last 12 months by agreement and product",
     "status": "answer", "intent": "data_query", "objects": ["dbo.fact_claims"],
     "metrics": ["last_12_months_revenue"], "result": {"available": true, "row_count": 214,
     "columns": ["Agreement", "Product", "Revenue (12 mo)"]}, "as_of": "2026-10-18"},
    {"ref": "T-2", "...": "..."}
  ]
}
```

- Injected into `INTENT_ROUTER_PROMPT` (v2.1) and into the follow-up nodes.
- Size budget: ≤ 600 tokens. Question text truncated to 200 characters; no result rows.
- Empty when the session has no prior answered turn. Then "the last response" cannot be resolved, and the router answers with `help`-style guidance ("There's no earlier answer in this session yet").

---

## 5. Router & reference resolution

### 5.1 Router (`INTENT_ROUTER_PROMPT` v2.1)
- New intents: `explain_previous`, `result_followup`, `refine_previous`, `help`.
- Structured output: `{intent, target_ref: "T-1" | null, confidence, rewritten_question?: null}`.
- **Keyword fast path** (deterministic, before the LLM): phrases such as "last response", "previous answer", "how did you", "how you got", "show (me) the sql", "which filter", "why did you", "that table", "same for", "break it down", "what can you do". The fast path suggests an intent, and the LLM confirms it. If they disagree, the LLM decides unless its confidence is < 0.6, in which case ask a short clarification.
- **Few-shot examples** include misspelled and informal phrasings, among them the observed message *"can you explain me how you achive the last response"* → `explain_previous`, `T-1`.

### 5.2 `resolve_target_turn`
1. If the router returned `target_ref`, use it.
2. "last / previous / that answer" → the most recent turn with status `answer` (skip clarifications, notices and errors).
3. Descriptive references ("the revenue one", "the margin question") → match against the last 10 turns' questions, objects and metrics (embedding similarity + keyword overlap). Exactly one clear match → use it. More than one → **clarification block** with up to 3 options ("Which answer do you mean? · Revenue by agreement (12:41) · Gross margin by franchise (12:50)").
4. The target must belong to the **same user and session**; otherwise behave as "not found". Cross-session references ("the answer I got yesterday") are out of scope this stage: reply with a pointer to the history sidebar.

---

## 6. `explain_turn`

**Input:** the target turn's stored record: question, rewritten question (if any), clarifications applied, grounding trace (objects, metrics + formulas, filters + rule reasons, join path, as-of date, data mode), row count, truncation, SQL, correction attempts and their reasons, validator warnings, and the query plan if Part A is implemented.

**Output blocks:**
- `text`: a plain-language explanation, 3–8 sentences, built in two steps:
  1. **Templates** produce fact lines from the record, e.g.:
     - "I read 'revenue' as posted claims revenue: SUM(CLAIM_SUB_TOTAL_2)."
     - "Resubmitted chargebacks (category C) were excluded."
     - "The window was the 12 months up to the latest claim date, 2026-10-18."
     - "Results were grouped by agreement and product: 214 rows."
     - "The first SQL draft was corrected once: a missing condition-type filter."
  2. The LLM **only rephrases and orders** those lines (`EXPLAIN_TURN_PROMPT` v1.0). It may not add facts.
- `record`: objects used, metrics, filters, time window, as-of, row count, data mode.
- SQL is included only when the user asks for it ("show me the SQL", "what query did you run") as a `text` block with a fenced `sql` code block; otherwise it stays in the Details tab.

**Focused questions:** "Why is category C excluded?" → the filter's rule reason from the trace plus the ontology rule text for that rule id (`CLAIM_CATEGORY_C`). "Which tables?" → objects only. The router passes a `focus` field (`all | filters | objects | formula | sql | time_window | corrections`).

**Truthfulness check:** every object, column, number and rule mentioned in the final text must appear in the turn record (or, for rule explanations, in the ontology rule text). On a violation, regenerate once, then fall back to the template lines unchanged.

**Non-data turns:** explaining a NOT_DOCUMENTED turn → state what wasn't documented and that it was logged; explaining a clarification → state which ambiguity was resolved and how.

---

## 7. `result_followup`

**Allowed operations** (closed set, implemented in pandas/pyarrow on the stored result; no free code, no SQL):

| Operation | Example |
|---|---|
| `top_n` / `bottom_n` by a column | "Which agreement is highest?" · "Top 5 products" |
| `sum` / `avg` / `min` / `max` / `count` of a column | "What's the total revenue in that table?" |
| `filter` on a column value (equals / contains / range) | "Only rows for franchise X" |
| `sort` by a column | "Sort by revenue descending" |
| `row_count` / `columns` | "How many rows were there?" |
| `lookup` a value | "What was the revenue for agreement 0000045012?" |

- The LLM maps the question to `{operation, column, value?, n?}` using the stored column list. Columns are matched by label or name only.
- **Truncation rule:** if the stored result was capped (`truncated=true`), an aggregate over it would be wrong. Then don't compute: switch to `refine_previous` and run a proper query, telling the user why ("The earlier result was a preview of 2,148 rows, so I re-queried for an exact total").
- **Percent/currency/identifier semantics are kept:** reuse the stored column metadata so displays follow `plan_ui.md` §5.6 (e.g. sums of currency stay currency; identifiers never summed).
- Not answerable (column missing, operation outside the set) → `refine_previous`.
- Output: the usual blocks (`scalar` for totals, `table` for top-N, etc.) and a short `text` saying it came from the earlier result ("From the result of your previous question (as of 2026-10-18)").

---

## 8. `refine_previous` (`rewrite_standalone`)

- Input: the target turn's question, rewritten question, clarifications applied, and grounding (or plan), plus the new instruction.
- `STANDALONE_REWRITE_PROMPT` (v1.0) produces one standalone business question that keeps the earlier interpretation and clarifications and applies the change. For example: "Revenue by agreement and product, last 12 months" + "same for last quarter" → "Posted claims revenue by agreement and product for the last calendar quarter".
- The rewritten question goes through the normal `data_query` path (grounding, SQL, validation…), with the earlier clarifications pre-applied so the user isn't asked the same thing twice.
- A progress step shows the rewrite: "Understood as: …". The user can correct it in the next message.
- If the change itself is ambiguous ("last quarter": calendar or fiscal?), the normal clarification flow applies. Fiscal periods are only used where the ontology documents them.

---

## 9. `help_answer`

- Built from the ontology, not invented. It lists the business areas covered (entity descriptions), 5–8 example questions from `eval/golden_questions.yml`, and what's available in the current environment (e.g. procedures only in `azure`).
- Output: `text` + `list` of example questions (rendered as clickable chips in the UI).

---

## 10. Backlog hygiene

- `OntologyBacklog` rows are written **only** when the intent is `data_query` / `refine_previous` **and** grounding found a business term it couldn't map.
- `explain_previous`, `result_followup`, `help`, guardrail blocks and router-level confusion never create backlog rows.
- One-off clean-up script: flag existing backlog rows whose text matches the follow-up fast-path phrases, for admin review (`GET /admin/backlog?suspected_meta=true`).

---

## 11. API, storage & UI

**API (`plan.md` §11a)**
- No new endpoints needed: follow-ups go through `POST /v1/sessions/{id}/messages`.
- The terminal `AnswerPayload` gets `followup: {kind, target_request_id, rewritten_question?, source: "turn_record" | "stored_result" | "new_query"}`.
- `GET /v1/sessions/{id}/turns/{request_id}` (already used by the UI) is the canonical turn record. `explain_turn` reads the same service function, so the API view and the explanation never diverge.

**Storage**
- `ChatSessionLog` adds `intent`, `followup_kind`, `target_request_id`, `rewritten_question`, `explain_focus` (all nullable).
- The turn record must keep everything `explain_turn` needs (trace, SQL, correction history, clarifications) for as long as the session is retained. Retention purge removes them together with the session, never separately.

**UI (`plan_ui.md`)**
- A small "About this answer" chip under each answer sends "Explain how you got this answer" with `target_ref` set to that turn, so there's no need to type it.
- For follow-ups, show a one-line source tag above the answer:
  - "Explaining your answer from 12:41"
  - "From your previous result (no new query)"
  - "Re-ran as: <rewritten question>"
- Reference clarifications ("Which answer do you mean?") use the existing clarification buttons.

---

## 12. With the thinking layer (`nextphase_improve.md` Part A)

If Part A is implemented, the stored `QueryPlan` becomes the main source for `explain_turn`: its term mappings, strategy reason and filter reasons give a step-by-step "here's how I read your question" explanation, and `refine_previous` reuses the plan directly instead of re-grounding from text. Without Part A, everything in this document works from the grounding trace.

---

## 13. Validation (add to `validation_plan.md` as section **FU**)

| ID | Check | Level | Env | Pass criteria | Gate |
|---|---|---|---|---|---|
| FU-01 | Router: observed message | U | L | *"can you explain me how you achive the last response"* → `explain_previous`, `T-1` | PR |
| FU-02 | Router: follow-up set | E2E | L+A | `eval/followups/router_set.yml` (≥ 120 phrasings, incl. typos and informal English): intent accuracy ≥ 95%; data questions misrouted to follow-up intents ≤ 2% | PR (L), REL (A) |
| FU-03 | No ontology calls for meta questions | I | L | `explain_previous` / `help` / `result_followup` turns make 0 `describe_object` / `resolve_ontology` calls and execute 0 SQL | PR |
| FU-04 | No backlog pollution | I | L | Follow-up and help turns create 0 `OntologyBacklog` rows; a real undocumented concept still creates one | PR |
| FU-05 | Explanation is truthful | I | L+A | Every object, number, column and rule in the explanation appears in the turn record or the ontology rule text (automatic check, 100%) | PR |
| FU-06 | Focused explanations | E2E | L | "Show me the SQL" returns the stored SQL exactly; "which filters" lists exactly the trace's filters; "why category C" quotes the rule reason | PR |
| FU-07 | Works after compaction and restart | E2E | L+A | Force compaction and restart, then "explain the first answer" still resolves and is correct | PR (L), REL (A) |
| FU-08 | Target resolution | E2E | L | "the revenue one" resolves when unique; two candidates → clarification with options; no prior answer → help-style reply | PR |
| FU-09 | Isolation | S | L+A | A user can't explain or query another user's or another session's turn (behaves as not found) | PR |
| FU-10 | Result follow-ups use stored data | I | L | top-N / sum / count / lookup computed from the stored result match a reference calculation; 0 SQL executed | PR |
| FU-11 | Truncated result → re-query | I | L | Aggregate on a truncated stored result switches to `refine_previous` and says why; total matches the full query | PR |
| FU-12 | Display semantics preserved | U | L | Follow-up results keep identifier, currency and percent display rules (leading zeros intact, no summing identifiers) | PR |
| FU-13 | Refinement keeps clarifications | E2E | L+A | After clarifying "price = agreement price", "same for product X" re-runs without asking again and uses ZBPR | PR |
| FU-14 | Rewrite is shown | E2E | L | Refinements show "Re-ran as: …" and the rewritten question is stored | PR |
| FU-15 | Help is grounded | U | L | Help lists only ontology areas and golden example questions; procedure availability matches `APP_ENV` | PR |
| FU-16 | Latency | P | A | p95 for `explain_previous` and `result_followup` ≤ 3 s (no SQL, one LLM call) | REL |

---

## 14. Build order

1. `build_turn_context` from `ChatSessionLog` + router v2.1 (new intents, fast path, few-shots incl. the observed message). Tests FU-01, FU-02.
2. Backlog hygiene rule + clean-up flag. Test FU-04.
3. `resolve_target_turn` with interrupt-based clarification. Tests FU-08, FU-09.
4. `explain_turn`: templates, `EXPLAIN_TURN_PROMPT`, focus handling, truthfulness check. Tests FU-03, FU-05, FU-06, FU-07.
5. `result_followup`: closed operation set on stored results, truncation rule, display semantics. Tests FU-10 – FU-12.
6. `rewrite_standalone` + `refine_previous` wiring, clarification carry-over. Tests FU-13, FU-14.
7. `help_answer`. Test FU-15.
8. API payload `followup` field, storage columns (Alembic, SQLite + Azure SQL), UI chip and source tags.
9. Azure pre-prod: FU-02, FU-07, FU-13 on Azure, FU-16 latency.

---

## 15. Exit criteria

- The observed message and all `router_set.yml` variants route correctly (FU-01, FU-02), and none of them produce NOT_DOCUMENTED or backlog rows.
- Every explanation passes the truthfulness check (FU-05) and works after compaction and restart (FU-07).
- Result follow-ups never run SQL on an untruncated stored result, and always re-query when the stored result is truncated (FU-10, FU-11).
- All FU tests pass (`PR` locally, `REL` in Azure pre-prod).
