# 01. Project overview

## The 60-second pitch
"I built a conversational analytics assistant for pricing and contract analysts. They ask business questions
in plain English, for example 'what is the agreement price for each product on agreement 12345?' or 'which
products are common to our top five agreements?', and get a business answer with the table underneath.

It answers only from a documented data model, an ontology of the Gold layer in Microsoft Fabric, so it says
'not documented' instead of guessing. Under the hood a LangGraph workflow classifies the request, grounds it
in the ontology, generates T-SQL, validates it on a separate MCP server, runs it read-only, checks that the
result really answers the question, and writes the answer. It supports follow-ups such as 'explain that',
'draft an email to my manager' and 'give me all rows in Excel', PDF and PowerPoint exports, and stopping a
running answer, all through one REST and streaming API.

The hardest part was accuracy, not plumbing. I built a real-model conversation test set from actual user
misses, measured a baseline, and improved it from 25 of 27 to 27 of 27 turns, then moved from patching
rules to an agent that checks and fixes its own queries."

## The problem it solves
* Analysts depend on BI developers for every new question; simple questions take days.
* Generic chat-to-SQL tools hallucinate table names, joins and code meanings. In pricing, a wrong number is
  worse than no number.
* So the requirements were: answer only from documented data, show how every number was produced, never
  write to the database, and keep a conversation going (follow-ups, explanations, exports).

## The two back-end services (independent, no shared code)
| Service | Port | Role |
|---|---|---|
| `mcp_server/` | 8001 | Owns the data: ontology, retrieval (Chroma), SQL validation (sqlglot), read-only execution, report rendering. Exposed as MCP tools. |
| `api/` | 8000 | Owns the conversation: auth (JWT locally, Entra ID on Azure), sessions, the LangGraph workflow, prompt packs, streaming (SSE), history and summaries. |

Ownership rule: **API = conversation, MCP = data.** Clients only use the REST API. Cross-service behaviour
is tested in `system_tests/`.

## Tech stack
Python 3.12, FastAPI, LangGraph 1.2 and LangChain 1.5, pydantic v2 and pydantic-settings, SQLAlchemy +
Alembic, FastMCP 4, sqlglot, Chroma, pytest. Local data is a
SQLite mirror of the Gold layer; Azure uses Fabric SQL, Azure SQL for state, Azure OpenAI.

## Numbers worth remembering
* Tests: API about 550, MCP server about 430, system 6, plus real-model evaluations.
* Accuracy: conversation evaluation 25 of 27 turns before the accuracy work, 27 of 27 after; a follow-up
  set of 18 conversations is used to compare the classic pipeline with the agent.
* Answer shape: business explanation first, a 10-row table preview, then an offer of every row in Excel.
