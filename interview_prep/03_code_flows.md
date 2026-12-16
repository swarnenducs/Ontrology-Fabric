# 03. Code flows (simplified from the real code)

Each flow names the real files so you can open them before an interview.

---

## Flow 1. A question, end to end
`api/nl2sql_api/rest/routes_v1.py`, `graph/workflow.py`, `graph/nodes.py`

```python
# REST: take the session lease, run the turn in a worker thread, stream events
@router.post("/sessions/{session_id}/messages")
def send_message(session_id, body, user=Depends(current_user), svc=Depends(services)):
    token = svc.chat.acquire(user.user_id, session_id)            # 409 if another turn is running
    return stream_turn(
        lambda on_step, should_stop: svc.workflow.run_turn(
            session_id, user.user_id, body.text, on_step=on_step, should_stop=should_stop),
        lambda: svc.chat.release(session_id, token), body.request_id, svc.chat, session_id)

# Workflow: stream the graph node by node; report progress; honour Stop
def _run(self, payload, session_id, user_id, on_step, should_stop=None):
    for chunk in self.graph.stream(payload, self.config(session_id, user_id), stream_mode="updates"):
        for node in chunk:
            on_step(node)                                           # -> SSE "progress"
        if should_stop and not answered and should_stop():
            stopped = True
            break
    ...

# A node: one LLM call through an external prompt pack, validated output
def generate_sql(self, state):
    out = self._llm(state, "SQL_GENERATION_PROMPT", {
        "question": state["question"], "context_yaml": state["context_yaml"],
        "grounding": state["grounding"], "row_cap": self.s.QUERY_ROW_CAP, ...})
    return {"sql": out.sql, "attempts": state["attempts"] + 1}
```
Talking point: nodes return **partial state updates**; LangGraph merges them with reducers and checkpoints
after each node.

---

## Flow 2. The analyst agent loop (think, act, repeat)
`api/nl2sql_api/graph/analyst_agent.py`

```python
class AnalystAgent:
    def build(self, tools, payload, state, session_id):
        def think(s):
            if self.nodes.should_stop(session_id): return {"ended": "stopped"}
            if s["steps"] >= budget:               return {"ended": "budget"}
            ai = self.nodes.d.llm.step("ANALYST_AGENT_PROMPT", payload, s["messages"], bound_tools)
            finish = next((c for c in ai.tool_calls if c["name"] == "finish"), None)
            if finish:                                   # structured outcome, validated by pydantic
                return {"messages": [ai], "conclusion": AnalystConclusion(**finish["args"]).model_dump(),
                        "ended": "finished"}
            return {"messages": [ai], "steps": s["steps"] + 1}

        def act(s):                                      # run what the model asked for
            return {"messages": [ToolMessage(json.dumps(by_name[c["name"]].invoke(c["args"])),
                                             tool_call_id=c["id"]) for c in s["messages"][-1].tool_calls]}

        g = StateGraph(AgentState)
        g.add_node("think", think); g.add_node("act", act)
        g.add_edge(START, "think")
        g.add_conditional_edges("think", route, ["act", "think", END])
        g.add_edge("act", "think")
        return g.compile()

class AnalystTools:
    def run_query(self, sql, purpose=""):                # every query goes through the MCP validator
        q = self.nodes._mcp(self.state, self.nodes.d.mcp.execute_readonly_sql, sql, flags)
        if q.status == "invalid":
            return {"status": "invalid", "errors": [...], "hint": "Fix every error and run again."}
        qid = f"Q{len(self.runs) + 1}"; self.runs[qid] = q
        return {"query_id": qid, "columns": q.columns, "row_count": q.row_count,
                "first_rows": q.rows[:20], "shape_problems": result_problems(...)}
```
Talking points: the model must call a tool every step (`tool_choice="any"`), ends with a typed `finish`,
has a step budget, and never produces the user-facing numbers; those come from the stored result.

---

## Flow 3. Checking that a result answers the question (classic pipeline)
`graph/nodes.py: result_problems, review_result, correct_sql`

```python
def result_problems(question, sql, columns, rows, row_count):
    problems = []
    if len(columns) == 1 and len(rows) >= 3 and len({repr(r[0]) for r in rows}) * 2 <= len(rows):
        problems.append(("The result repeats the same values...", "Select the distinct values..."))
    for m in _SQL_TOP.finditer(sql):                     # a large self-imposed TOP the result filled
        if row_count == int(m.group(1)) >= 50 and not wants_top_n: problems.append(...)
    return problems

def review_result(self, state):
    found = result_problems(...)                          # cheap code checks first
    review = found and {...} or self._llm(state, "RESULT_REVIEW_PROMPT", {...})   # then the model
    if not review["answers_question"] and rounds < 1 and attempts < max_attempts:
        return {"review": review, "result": None}        # -> correct_sql with the reason
    return {"review": {**review, "caution": True}}        # second no: answer with a visible caution
```

---

## Flow 4. Stop button
`services/chat_service.py, rest/routes_v1.py, graph/workflow.py`

```python
class ChatService:
    def stop(self, user_id, session_id, wait_s=30.0):
        turn = self._running.get(session_id)              # registered by stream_turn
        if turn is None: return False
        turn.stop.set()                                   # checked between steps
        turn.done.wait(wait_s)                            # returns once the lease is released
        return True

# Workflow, when stopped: drop the half-finished turn from memory
def _discard(self, config, state, rid):
    remove = [RemoveMessage(id=m.id) for m in state["messages"] if request_id_of(m) == rid]
    self.graph.update_state(config, {"messages": remove}, as_node="log_turn")
```
Talking points: the stop is cooperative (checked between steps, so a model call already under way
finishes); the endpoint returns only once the session lease is free, so the next question is never refused
as busy; a client that disconnects mid-stream stops the turn the same way.

---

## Flow 5. "Yes" to the Excel offer (deterministic fast path)
`graph/followup_routing.py, graph/nodes.py: intent_router, full_results`

```python
FULL_RESULTS_OFFER = "in Excel?"                      # closing words of the offer in the last answer
def accepts_full_results_offer(question, last_answer):
    return bool(last_answer and FULL_RESULTS_OFFER in last_answer and _AFFIRM.match(_norm(question)))

def intent_router(self, state):
    if accepts_full_results_offer(state["question"], last_ai_text):
        return {"intent": "full_results", ...}         # no model call: unambiguous and checkable
```
Talking point: rules are kept only where the meaning is unambiguous and checkable; everything else is the
model's decision.

---

## Flow 6. Export formats follow the user's words
`graph/followup_routing.py: clear_export_request, check_export_decision`

```python
def check_export_decision(question, intent, formats):
    if intent not in ("export_ppt", "export_pdf"): return intent, []
    named = named_export_formats(question)           # "pdf", "ppt", "slides", ...
    if named: return ("export_ppt" if "pptx" in named else "export_pdf"), named
    if not _EXPORT_WORDS.search(question): return "data_query", []   # model guessed export: it is data
    return intent, ["pptx" if intent == "export_ppt" else "pdf"]      # never two files unasked
```
Bug it fixed: "export pdf" produced a PowerPoint and a PDF because the model answered `export_ppt`.
