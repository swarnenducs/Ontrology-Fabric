# 02. Architecture

## The picture to draw
```
              client (any)
                  |  REST + SSE          one API contract (openapi.json), typed answer blocks
                  v
   +----------------------------------+
   |  API (:8000)  FastAPI            |
   |  auth (JWT / Entra) + sessions   |---- context store (SQLite / Azure SQL): sessions, turns, logs,
   |  LangGraph workflow              |     summaries, ontology backlog, exports
   |  prompt packs (.md, versioned)   |---- checkpointer: conversation state per session
   |  LLM (OpenAI / Azure OpenAI)     |---- result store: full rows of every answer (JSON files)
   +----------------------------------+
                 | MCP (streamable HTTP)
                 v
   +----------------------------------+
   |  MCP server (:8001)  FastMCP     |---- ontology YAML + Chroma embeddings (retrieval)
   |  resolve_ontology, describe,     |---- sqlglot validator (read-only, documented objects only)
   |  validate_sql, execute_readonly, |---- Gold data: SQLite mirror locally, Fabric SQL on Azure
   |  procedures, PPT / PDF reports   |
   +----------------------------------+
```

## Why these boundaries
* **MCP server owns the data.** Everything that touches tables, the ontology or SQL lives here, behind
  read-only tools. The LLM side can never run something the validator did not approve. It is also reusable:
  any MCP client (another agent, an IDE assistant) can use the same tools.
* **API owns the conversation.** State, memory, prompts, the workflow, auth and streaming.
* **Clients get typed answer blocks** (text, table, notice, file, email, clarification), never prose to
  parse, so any client can render an answer without changes to the API.

## The workflow (LangGraph)
```
manage_context -> build_turn_context -> intent_router
   intent_router -> ground_question            (data question)
                 -> resolve_target_turn        (explain / follow-up / email / Excel on an earlier answer)
                 -> describe_object | plan_document | help_answer | summarize_session
   ground_question -> clarify (interrupt, waits for the user) | respond_not_documented | collect_params
                   -> classic: plan_strategy -> generate_sql -> validate_sql -> execute_sql
                                -> review_result -> (correct_sql loop) -> format_answer
                   -> agent:   analyst_agent -> format_answer
   every path -> log_turn -> END
```
* State is a typed dict with reducers (messages are merged with `add_messages`, result references are
  appended). The checkpointer saves state after every node, so a clarification question can wait for the
  user (LangGraph `interrupt`) and resume later, even after a restart.
* The graph has 100% edge coverage in tests: a test asserts every edge is crossed by some scenario.

## Request lifecycle (one question)
1. `POST /v1/sessions/{id}/messages` takes the **session lease** (an atomic UPDATE on the session row), so
   only one turn runs per session, across app instances too.
2. A worker thread runs the workflow and pushes progress into a queue; the response streams Server-Sent
   Events: `progress` (one per step), then `answer | clarification | not_documented | error`, then `done`.
3. Nodes call the LLM through `PromptRunner` (structured output validated by pydantic) and the data through
   the MCP gateway; every call is recorded in a per-turn call log (shown in Details).
4. `format_answer` turns the stored result into typed blocks: business text first, a 10-row table preview,
   then "Would you like all N rows in Excel?".
5. `log_turn` writes the turn (SQL, objects, row count, latency, call log) to the context store.

## Memory and context
* Recent messages go to prompts within a token budget; older turns are compacted into a running summary by
  an LLM prompt (with a fallback when the model is down).
* Every answer's full rows are kept in the result store, referenced from the turn, so follow-ups ("top 3 of
  that", "all rows in Excel") work without re-running the query.
* Session summaries run in the background with a lease, retries and a rate-limit cool-down.

## Environments
`APP_ENV=local` (SQLite everything, dev tokens, synthetic Gold mirror) or `azure` (Entra ID, Azure SQL,
Fabric, Azure OpenAI). `APP_ENV` is read in one place (`config.py`); everything else reads settings.
