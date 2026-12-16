# 04. Design decisions and trade-offs

Practise each as: **what I chose, the alternative, why.**

| # | Decision | Alternative rejected | Why |
|---|---|---|---|
| 1 | **Data access only through an MCP server** with read-only tools | Let the LLM workflow connect to the database | One place enforces read-only, documented objects and row caps; the model can never run unvalidated SQL; the tools are reusable by any MCP client. |
| 2 | **Ontology first ("not documented" over guessing)** | Give the model the raw schema | Raw schemas invite invented joins and code meanings. The ontology carries meaning, default filters and metrics, and unknown requests are logged to a backlog for the data team. |
| 3 | **SQL validated by parsing (sqlglot T-SQL AST)** | Regex checks | Regex misses CTEs, aliases and nested scopes. The AST resolves every column to its table and rejects writes, `SELECT *` and undocumented objects. |
| 4 | **LangGraph state machine** | One big prompt, or a hand-written loop | Explicit nodes and edges are testable (100% edge coverage), checkpointed after each step (clarifications can wait for days), and observable per step (progress events, call logs). |
| 5 | **Prompts as external, versioned Markdown packs** | Prompts in Python strings | Business people can review the wording; a version gate refuses a changed prompt without a version bump; fingerprints are recorded, so every logged answer can be traced to the exact prompt. |
| 6 | **Structured output for every model call** (pydantic models) | Parse free text | Invalid shapes fail loudly and are retried or reported, never half-parsed. |
| 7 | **Temperature 0 and a fixed seed** | Default temperature | Fewer creative answers. Measured: still not fully repeatable (the same question once gave a correct `DISTINCT` and once 500 repeated rows), so it reduces risk but does not replace checks. |
| 8 | **Rules only where meaning is unambiguous and checkable**; the model decides the rest | Rules for every situation | Rules do not scale; each one fixed one phrasing and broke another. Kept rules: a bare "yes" to the Excel offer, named export formats, no earlier result to work on. |
| 9 | **Check the result, not just the SQL** (code shape checks, a model reviewer, then the agent) | Trust a query that runs | Valid SQL can still answer the wrong question: repeated rows, a self-imposed limit, a null-unsafe filter returning zero. |
| 10 | **Analyst agent behind a setting, measured against the classic pipeline** | Switch everything to an agent at once | Agents cost more calls and are less predictable. A flag plus the same real-model test set gives a data-driven decision and an instant rollback. |
| 11 | **The model never writes the figures shown to the user** | Let the model summarise numbers freely | Numbers in the answer come from the stored result; explanations are checked for numbers that are not in the data and retried. |
| 12 | **One turn per session via a lease row** (atomic UPDATE) | A database transaction held for the whole turn | A long transaction blocks the workflow's own writes on SQLite and does not work across instances; the lease expires if a process dies. |
| 13 | **Server-Sent Events for streaming** | WebSockets | One-way progress is all that is needed; SSE works through proxies and plain HTTP auth, and is simple to test. |
| 14 | **Cooperative Stop** (checked between steps, turn discarded) | Kill the thread | Threads cannot be killed safely; stopping at a step boundary keeps the checkpoint consistent, and the stopped question is removed from memory so it never affects later answers. |
| 15 | **Typed answer blocks** (text, table, notice, file, email, clarification) | Markdown only | Clients render tables, offers and files without parsing prose; the contract is versioned and tested. |

## What I would do differently or next
* Put the data facts (null-safe indicator columns, current-row filters, the meaning of "business impact")
  into the ontology and enforce them in the validator from day one, instead of discovering them as bugs.
* Start with the evaluation set before features: every real miss becomes a test case.
* Route with the model plus retrieved example questions (embeddings) rather than regex hints.
* Try a stronger model for the agent and compare cost per correct answer, not cost per call.
