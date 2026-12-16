# 06. Likely questions, with answers

## System design
**Q: How does a question become an answer?**
Intent routing, grounding in the ontology (retrieval plus a grounding prompt that can ask a clarifying
question or say not documented), SQL generation, validation and read-only execution on the MCP server, a
check that the result answers the question, then a business answer from the stored rows. Each step is a
LangGraph node; state is checkpointed after each one; progress streams to the client over SSE.

**Q: Why MCP?**
It separates "who may touch data" from "who talks to the user". The MCP server enforces read-only,
documented-only, row-capped access in one place, and any MCP client can reuse the same tools.

**Q: How do you handle conversation memory?**
Recent messages within a token budget, older turns compacted into a running summary, and the full rows of
every answer in a result store so follow-ups do not re-run queries. The agent also receives the identifier
values of the last answers, so "these five agreements" means exactly those five.

**Q: How do you scale it?**
The API is stateless apart from the checkpointer and context store (Azure SQL on Azure), so it scales
horizontally; the session lease is a database row, so one-turn-per-session holds across instances. The MCP
server scales separately; queries are capped and time-limited.

**Q: What happens when the LLM is down or rate-limited?**
Each model call maps failures to a clear message; background summaries wait for a cool-down (honouring
Retry-After) instead of hammering the provider, and give up after a quiet period.

## LLM and agents
**Q: Pipeline or agent?**
Both, measured. The classic pipeline is predictable and cheap; the agent writes, runs, inspects and fixes
its own queries, which handles new situations without new rules. It sits behind a setting and is compared on
the same real-model conversations before it becomes the default.

**Q: How do you stop an agent from looping or doing something unsafe?**
A step budget, a forced tool call every step, a typed `finish` tool, all queries through the MCP validator,
the user's Stop checked before every step, and the agent never writes the user-facing numbers.

**Q: How do you reduce hallucination?** See 05: grounding, validation, result checks, number checks, low
temperature, and measuring with real conversations.

## Testing
**Q: How do you test something that calls an LLM?**
A stub model scripted per prompt name for deterministic tests (including failures: timeouts, rate limits,
malformed output), a fake MCP server validated against the real API contract, 100% graph edge coverage, and
separate real-model evaluations that are run on demand and compared over time.

## Four bug stories (symptom, cause, fix, proof, prevention)
1. **"Export pdf" also produced a PowerPoint.** Cause: the model returned `export_ppt` and the code built
   every format the model listed. Fix: formats come from the user's words; no model call for clear requests;
   never two files unasked. Proof: the session log showed the miss; two regression tests use the model's
   wrong answer. Prevention: model decisions that have checkable evidence in the user's words are verified.
2. **"What classes of trade are there?" returned 500 repeated codes.** Cause: wrong grain, one row per
   membership. Fix: SQL shape rules plus a code check for repeated values that triggers a corrected query.
   Proof: baseline 25 of 27 to 27 of 27 on the real model. Prevention: result checks, not just SQL checks.
3. **"How many products on agreement 12345?" answered 0; the truth was 19.** Cause: `flag <> 'X'` drops
   rows where the flag is empty (NULL). Fix: null-safe rule for indicator columns. Lesson: my evaluation
   passed because it did not check the number; I tightened the assertions.
4. **"Common products of these five agreements" found nothing.** Cause: the query invented its own "top 5"
   instead of using the five just shown, plus the null-flag bug. The real answer: none on all five, two on
   three of five. Fix: the agent receives the earlier answer's identifier values and a rule to fall back to
   "most shared". Proof: a real-model test case checks the query uses agreement 0000012345.

## Questions to ask them
* How do you measure the quality of AI features in production today?
* Where do data definitions (metrics, filters) live in your organisation, and who owns them?
* What is your tolerance for an AI answer that says "not documented" instead of guessing?
