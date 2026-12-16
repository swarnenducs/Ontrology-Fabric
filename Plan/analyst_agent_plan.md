# Analyst agent: plan and design

## Why
Fixing wrong answers one rule at a time does not scale. The fixes so far fell into three kinds:

| Kind | Examples | Where it belongs |
|---|---|---|
| Facts about the data | an indicator column can be empty; dimension tables keep old versions; "business impact" means revenue | the ontology and the MCP validator, written once and enforced by code |
| Understanding the conversation | "these five agreements" are the five just shown; "among them" | an intelligent layer, not regex |
| Judging the answer | zero rows, duplicates, "none common to all five, so show the most shared" | an intelligent layer that checks its own work |

The analyst agent is that intelligent layer for data questions.

## Where it sits
```
question -> intent router -> ground_question -> [ analyst_agent ] -> format_answer -> log_turn
                                   |                   |
                                   |                   +-> clarify / respond_not_documented / respond_failure
                                   +-> clarify / not documented / procedure (unchanged)
```
* It replaces the fixed chain `plan_strategy -> generate_sql -> validate_sql -> correct_sql -> execute_sql ->
  review_result` when `ANALYST_AGENT_ENABLED=true`. Off, the graph is exactly the classic one.
* Grounding stays in front of it: not documented, clarifying questions and procedures are decided as before.
* `format_answer` stays after it, so answers, tables, the Excel offer, explain and email work unchanged.
* Nothing changes in `mcp_server/`, `ui/` or `web/`.

## Code (class based)
| File | What |
|---|---|
| `api/nl2sql_api/graph/analyst_agent.py` | `AnalystTools` (the tools, over the MCP gateway), `AnalystAgent` (the loop and the outcome), `AgentState` |
| `api/nl2sql_api/prompts/packs/ANALYST_AGENT_PROMPT.md` | the agent's prompt, external and versioned |
| `api/nl2sql_api/prompts/packs/_shared/analyst_tools.md` | what each tool does, in plain words |
| `api/nl2sql_api/prompts/models.py` | `AnalystConclusion`: the `finish` tool's arguments |
| `api/nl2sql_api/prompts/runner.py` | `PromptRunner.step`: one tool-calling step (`bind_tools`, `tool_choice="any"`) |
| `api/nl2sql_api/graph/nodes.py` | `Nodes.analyst_agent`, `route_agent`, `should_stop`, `llm_failure_text` |
| `api/tests/integration/test_analyst_agent.py` | 11 scenarios with the stub model |

## The loop
```
think --(tool calls)--> act --> think --> ... --(finish | budget | Stop | model failure)--> END
```
* `think`: one model step with the prompt pack and the conversation so far; the model must call a tool.
* `act`: runs the requested tools and returns their results as tool messages.
* Tools: `run_query` (validate and run on the MCP server, returns the first rows and shape problems),
  `describe_table`, `search_ontology`, `earlier_result`, and `finish` (ends with `AnalystConclusion`).
* The model sees the last three answers with their identifier values, so "these five" means exactly them.

## Guardrails that stay in code
* Every query is validated and run by the MCP server (read-only, documented objects, row cap).
* A fixed step budget (`ANALYST_AGENT_MAX_STEPS`, default 8). Out of steps: answer with the last good result
  and a visible caution, or fail politely when there is none.
* The user's Stop is checked before every step.
* The agent never writes the figures the user sees: `format_answer` does, from the stored result.
* Every model step and tool call is in the per-turn call log (Details, request log).

## Rollout
1. Done: agent behind `ANALYST_AGENT_ENABLED` (default off), all suites green.
2. Measure: the same real-model conversations (`eval/conversation_cases.yml`) with the classic pipeline and
   with the agent; compare turns passed, conversations fully right, time and model calls.
3. Turn it on by default only when it scores better.
4. Next: move data facts into the ontology and the validator; try a stronger model on the same tests; let
   the agent absorb the intent router if the scores support it.
