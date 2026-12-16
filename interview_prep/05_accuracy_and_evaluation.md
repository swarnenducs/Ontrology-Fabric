# 05. Accuracy, hallucination and evaluation

## Where hallucination can enter, and what stops it
| Risk | Guardrail |
|---|---|
| Invented tables, columns, joins, code meanings | Ontology-only context; evidence policy in every prompt; the sqlglot validator rejects undocumented objects and columns |
| Writing to the database | Validator allows one read-only statement; read-only connection; MCP tools annotated read-only |
| Wrong grain (500 repeated rows instead of 5 classes) | SQL shape rules; code checks for repeated values; the reviewer or agent re-runs the query |
| Silent truncation | Row cap is reported; a self-imposed `TOP` that the result fills is flagged; "Partial result" notices |
| Null-unsafe filters returning zero | Agent rule (indicator columns can be empty); planned: enforced by the validator |
| Invented numbers in explanations and emails | Every number in generated prose is checked against the result and facts; one retry, then a template fallback |
| Misrouting (export instead of data, a follow-up instead of a new query) | Named formats decide exports; a follow-up the earlier table cannot answer becomes a new query |
| Model randomness | Temperature 0 and a seed (reduces, does not remove: measured) |
| Model outage or rate limit | Clear messages; summaries retried later with a cool-down; follow-ups still work where possible |

## How quality is measured
1. **Unit and integration tests with a stub model**: deterministic, cover every graph edge, every failure.
2. **Golden evaluation**: questions with expected SQL properties and answers against the real model.
3. **Conversation evaluation** (`eval/conversation_cases.yml`, `eval/run_conversations.py`): multi-turn
   conversations taken from real user misses. Each turn is judged on the route taken (new query, from the
   previous answer, explain, email, Excel), status, SQL properties (for example must contain `DISTINCT` or a
   specific agreement number), repeated rows, words that must or must not appear, and no technical jargon.

## Results to quote
| Stage | Turns right | Conversations fully right |
|---|---|---|
| Baseline (before accuracy work) | 25 / 27 | 14 / 16 |
| After SQL rules, result review, export guard | 27 / 27 | 16 / 16 |

Honest caveat worth saying in an interview: after reaching 27 of 27 I read the actual answers and found two
still wrong in substance (a count of 0 instead of 19, and a zero count per class). The checks were too
lenient, so I tightened the test cases to check the real numbers. **A green evaluation is only as good as
its assertions.**

## Debugging approach I used
1. Reproduce from the conversation log (`chat_session_log`: question, intent, SQL, row count, call log).
2. Compute the true answer directly against the data.
3. Classify the cause: data fact, conversation understanding, or answer judgement.
4. Fix it at the right layer (ontology/validator, model decision, or checking loop), not with a one-off rule.
5. Add the conversation to the evaluation set; compare before and after on the real model.
