"""The analyst agent: writes, runs, checks and refines read-only queries for one grounded question.

It replaces the fixed chain plan_strategy -> generate_sql -> validate_sql -> correct_sql -> execute_sql ->
review_result when ``ANALYST_AGENT_ENABLED`` is on. Grounding (not documented, clarification, procedure)
happens before it, unchanged; the answer is written after it by ``format_answer``, unchanged.

Shape (a small LangGraph loop, ``AnalystAgent.build``)::

    think --(tool calls)--> act --> think --> ... --(finish | budget | stop | model failure)--> END

* ``think`` asks the model for its next step (``PromptRunner.step`` with the external ANALYST_AGENT_PROMPT
  pack and the tools bound); the model must call a tool.
* ``act`` runs the tools the model asked for (``AnalystTools``); every tool goes through the MCP gateway,
  so the server-side validator, read-only checks and row cap still apply.
* ``finish`` is a tool whose arguments are ``AnalystConclusion``: the work ends with a structured outcome.

Safety stays in code: queries are validated on the MCP server, the step budget is fixed, the user's Stop is
checked before every step, and the agent never writes the user-facing figures (``format_answer`` does, from
the stored result).
"""
from __future__ import annotations

import json
import logging
import re
import time
from typing import TYPE_CHECKING, Annotated, Any, TypedDict

from langchain_core.messages import AIMessage, AnyMessage, HumanMessage, ToolMessage
from langchain_core.tools import StructuredTool
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from pydantic import BaseModel, Field, ValidationError

from nl2sql_api.graph.mcp_gateway import QueryOut
from nl2sql_api.graph.results import ResultStoreError
from nl2sql_api.prompts.models import AnalystConclusion

if TYPE_CHECKING:
    from nl2sql_api.graph.nodes import Nodes
    from nl2sql_api.graph.state import GraphState

log = logging.getLogger(__name__)

PROMPT = "ANALYST_AGENT_PROMPT"
SHOW_ROWS = 20  # rows of a query result the model sees
KEY_VALUES = 50  # identifier values of an earlier result the model sees per column
EARLIER_TURNS = 3  # earlier results offered to the model
CONTEXT_CHARS = 12_000  # ontology context returned by search_ontology
_ID_COLUMN = re.compile(r"(?:^|_)(id|num|number|code|sku|key|no)(?:$|_)", re.IGNORECASE)


# ------------------------------------------------------------------------------------ tool arguments
class RunQueryArgs(BaseModel):
    sql: str = Field(description="one read-only T-SQL query (SELECT or WITH ... SELECT)")
    purpose: str = Field("", description="what this query checks or answers, in a few words")


class DescribeTableArgs(BaseModel):
    name: str = Field(description="a documented table or view name from the context")


class SearchOntologyArgs(BaseModel):
    question: str = Field(description="what to look up in the documented data")


class EarlierResultArgs(BaseModel):
    ref: str = Field(description="T-1 for the last answer, T-2 before it, or a request id")
    max_rows: int = Field(50, ge=1, le=200)


class AgentState(TypedDict):
    messages: Annotated[list[AnyMessage], add_messages]
    steps: int
    conclusion: dict[str, Any] | None
    ended: str | None  # finished | stopped | budget | failed
    failure: str | None


# ------------------------------------------------------------------------------------ tools
class AnalystTools:
    """The agent's tools for one turn. Every call goes through the workflow's MCP gateway and is logged."""

    def __init__(self, nodes: Nodes, state: GraphState) -> None:
        self.nodes = nodes
        self.state = state
        self.runs: dict[str, QueryOut] = {}  # query id -> successful result
        self.attempts = 0  # run_query calls, ok or not
        self.last_ok: str | None = None

    # -- the tools ----------------------------------------------------------------------------
    def run_query(self, sql: str, purpose: str = "") -> dict[str, Any]:
        from nl2sql_api.graph.nodes import _Failed, grounding_flags, result_problems

        self.attempts += 1
        question = self.state["question"]
        try:
            q = self.nodes._mcp(self.state, self.nodes.d.mcp.execute_readonly_sql, sql,
                                grounding_flags(question, self.state.get("grounding")))
        except _Failed as f:
            return {"status": "error", "error": str(f)}
        if q.status == "invalid":
            return {"status": "invalid", "errors": [f"{e.code}: {e.message}" for e in q.errors],
                    "hint": "Fix every error and run the query again."}
        if q.status != "ok":
            return {"status": q.status, "error": q.error or f"query {q.status}"}
        qid = f"Q{len(self.runs) + 1}"
        self.runs[qid] = q
        self.last_ok = qid
        problems = result_problems(question, q.sql or sql, q.columns, q.rows, q.row_count)
        return {"status": "ok", "query_id": qid, "columns": q.columns, "row_count": q.row_count,
                "truncated_at_row_cap": q.truncated, "first_rows": q.rows[:SHOW_ROWS],
                "shape_problems": [f"{p} {fix}" for p, fix in problems],
                "warnings": [w.message for w in q.warnings]}

    def describe_table(self, name: str) -> dict[str, Any]:
        from nl2sql_api.graph.nodes import _Failed

        try:
            out = self.nodes._mcp(self.state, self.nodes.d.mcp.describe_object, name)
        except _Failed as f:
            return {"status": "error", "error": str(f)}
        return {"status": out.status, "message": out.message,
                "matches": [m.model_dump() for m in out.matches][:3]}

    def search_ontology(self, question: str) -> dict[str, Any]:
        from nl2sql_api.graph.nodes import _Failed, _latest_clarifications

        try:
            res = self.nodes._mcp(self.state, self.nodes.d.mcp.resolve_ontology, question,
                                  _latest_clarifications(self.state.get("clarifications", [])))
        except _Failed as f:
            return {"status": "error", "error": str(f)}
        return {"status": res.status, "not_documented": res.not_documented, "objects": res.objects,
                "context_yaml": res.context_yaml if res.context.get("retrieval_mode") == "full" else res.context_yaml[:CONTEXT_CHARS]}

    def earlier_result(self, ref: str, max_rows: int = 50) -> dict[str, Any]:
        turn = self._turn(ref)
        if turn is None:
            return {"status": "not_found", "error": f"No earlier answer {ref} in this conversation."}
        stored = self._stored(turn)
        if stored is None:
            return {"status": "expired", "error": "That earlier result is no longer stored."}
        return {"status": "ok", "question": turn.get("question"), "columns": stored.get("columns") or [],
                "row_count": stored.get("row_count"), "rows": (stored.get("rows") or [])[:max_rows]}

    # -- what the model is given ----------------------------------------------------------------
    def as_langchain(self) -> list[StructuredTool]:
        return [
            StructuredTool.from_function(self.run_query, name="run_query", args_schema=RunQueryArgs,
                                         description="Validate and run one read-only query; see its result."),
            StructuredTool.from_function(self.describe_table, name="describe_table",
                                         args_schema=DescribeTableArgs,
                                         description="Documented columns and default filters of one object."),
            StructuredTool.from_function(self.search_ontology, name="search_ontology",
                                         args_schema=SearchOntologyArgs,
                                         description="Documented tables, metrics and rules for a question."),
            StructuredTool.from_function(self.earlier_result, name="earlier_result",
                                         args_schema=EarlierResultArgs,
                                         description="More rows of an earlier answer in this conversation."),
        ]

    def earlier_results(self) -> list[dict[str, Any]]:
        """The last few answers with their identifier values, so "these five agreements" means exactly them."""
        refs = list(self.state.get("turn_results") or [])[-EARLIER_TURNS:]
        out = []
        for i, turn in enumerate(reversed(refs), start=1):
            stored = self._stored(turn) or {}
            columns = list(stored.get("columns") or turn.get("columns") or [])
            rows = list(stored.get("rows") or [])
            keys = [c for c in columns if _ID_COLUMN.search(c)] or columns[:1]
            key_values = {}
            for c in keys[:3]:
                idx = columns.index(c)
                seen: list[str] = []
                for r in rows:
                    v = r[idx] if idx < len(r) else None
                    if v is not None and str(v) not in seen:
                        seen.append(str(v))
                    if len(seen) >= KEY_VALUES:
                        break
                key_values[c] = seen
            out.append({"ref": f"T-{i}", "request_id": turn.get("request_id"), "question": turn.get("question"),
                        "row_count": turn.get("row_count"), "columns": columns, "key_values": key_values})
        return out

    # -- helpers --------------------------------------------------------------------------------
    def _turn(self, ref: str) -> dict[str, Any] | None:
        turns = list(self.state.get("turn_results") or [])
        m = re.fullmatch(r"T-(\d+)", ref.strip(), re.IGNORECASE)
        if m:
            n = int(m.group(1))
            return turns[-n] if 1 <= n <= len(turns) else None
        return next((t for t in turns if t.get("request_id") == ref.strip()), None)

    def _stored(self, turn: dict[str, Any]) -> dict[str, Any] | None:
        if not turn.get("result_ref"):
            return None
        try:
            return self.nodes.d.results.load(turn["result_ref"])
        except ResultStoreError:
            return None


# ------------------------------------------------------------------------------------ the agent
class AnalystAgent:
    """One turn's analyst loop. ``run`` returns the workflow-state update for the rest of the graph."""

    def __init__(self, nodes: Nodes) -> None:
        self.nodes = nodes
        self.s = nodes.s

    def run(self, state: GraphState, session_id: str) -> dict[str, Any]:
        tools = AnalystTools(self.nodes, state)
        summary, turns = self.nodes._window(state)
        from nl2sql_api.graph.nodes import _latest_clarifications

        payload = {
            "question": state["question"], "context_yaml": state.get("context_yaml") or "",
            "grounding": state.get("grounding") or {}, "earlier_results": tools.earlier_results(),
            "clarifications": _latest_clarifications(state.get("clarifications", [])),
            "running_summary": summary, "recent_turns": turns, "step_budget": self.s.ANALYST_AGENT_MAX_STEPS,
            "row_cap": self.s.QUERY_ROW_CAP, "data_mode": self.nodes.d.data_mode,
        }
        graph = self.build(tools, payload, state, session_id)
        final = graph.invoke({"messages": [], "steps": 0, "conclusion": None, "ended": None, "failure": None},
                             {"recursion_limit": 4 * self.s.ANALYST_AGENT_MAX_STEPS + 10})
        return self.outcome(state, session_id, tools, final)

    # -- the loop -------------------------------------------------------------------------------
    def build(self, tools: AnalystTools, payload: dict[str, Any], state: GraphState, session_id: str):
        lc_tools = tools.as_langchain()
        by_name = {t.name: t for t in lc_tools}
        finish = StructuredTool.from_function(lambda **_: "done", name="finish", args_schema=AnalystConclusion,
                                              description="End your work with the outcome (call it alone, last).")
        bound = [*lc_tools, finish]
        budget = self.s.ANALYST_AGENT_MAX_STEPS
        rid = state.get("request_id")

        def think(s: AgentState) -> dict[str, Any]:
            if self.nodes.should_stop(session_id):
                return {"ended": "stopped"}
            if s["steps"] >= budget:
                return {"ended": "budget"}
            started = time.perf_counter()
            try:
                ai = self.nodes.d.llm.step(PROMPT, payload, s["messages"], bound)
                self.nodes._record_call(rid, "llm", PROMPT, started)
            except Exception as exc:  # noqa: BLE001 - mapped to a user-safe reason like every model call
                self.nodes._record_call(rid, "llm", PROMPT, started, status="error", error=type(exc).__name__)
                log.warning("analyst step failed: %s", type(exc).__name__)
                return {"ended": "failed", "failure": self.nodes.llm_failure_text(exc)}
            update: dict[str, Any] = {"messages": [ai], "steps": s["steps"] + 1}
            calls = list(getattr(ai, "tool_calls", None) or [])
            done = next((c for c in calls if c["name"] == "finish"), None)
            if done is not None:
                try:
                    update["conclusion"] = AnalystConclusion.model_validate(done.get("args") or {}).model_dump()
                    update["ended"] = "finished"
                except ValidationError as exc:
                    log.info("finish arguments did not validate: %s", exc.errors(include_url=False)[:2])
            elif not calls:
                update["messages"] = [ai, HumanMessage("Use a tool. Call finish when one query answers the question.")]
            return update

        def act(s: AgentState) -> dict[str, Any]:
            last = s["messages"][-1]
            out: list[ToolMessage] = []
            for call in getattr(last, "tool_calls", None) or []:
                name, args = call["name"], dict(call.get("args") or {})
                if name == "finish":  # only reached when its arguments were invalid
                    result: Any = {"error": "finish arguments did not match the schema; call finish again."}
                elif name in by_name:
                    try:
                        result = by_name[name].invoke(args)
                    except Exception as exc:  # noqa: BLE001 - a bad argument is reported back to the model
                        result = {"error": f"{type(exc).__name__}: {str(exc)[:300]}"}
                else:
                    result = {"error": f"unknown tool {name}"}
                payload = json.dumps(result, default=str)
                if name != "search_ontology":
                    payload = payload[:20_000]
                out.append(ToolMessage(payload, tool_call_id=call["id"], name=name))
            return {"messages": out}

        def route(s: AgentState) -> str:
            if s.get("ended"):
                return END
            last = s["messages"][-1] if s["messages"] else None
            return "act" if isinstance(last, AIMessage) and last.tool_calls else "think"

        g = StateGraph(AgentState)
        g.add_node("think", think)
        g.add_node("act", act)
        g.add_edge(START, "think")
        g.add_conditional_edges("think", route, ["act", "think", END])
        g.add_edge("act", "think")
        return g.compile()

    # -- the outcome ----------------------------------------------------------------------------
    def outcome(self, state: GraphState, session_id: str, tools: AnalystTools, final: AgentState) -> dict[str, Any]:
        ended = final.get("ended")
        c = final.get("conclusion") or {}
        info = {"steps": final.get("steps", 0), "queries": tools.attempts, "ended": ended,
                "status": c.get("status")}
        if ended == "stopped":
            return {"agent": info}  # the workflow stops after this node and discards the turn
        if ended == "failed":
            return {"agent": info, "failure": final.get("failure") or "The analysis could not be finished."}
        if c.get("status") == "not_documented":
            return {"agent": info, "not_documented": [c.get("not_documented_reason")
                                                      or "This is not in the documented data."]}
        if c.get("status") == "needs_clarification" and c.get("clarifying_question"):
            if (state.get("clarify_rounds") or 0) >= self.s.CLARIFY_MAX_ROUNDS:
                return {"agent": info, "failure": "I still cannot tell what you mean after several "
                                                  "clarifications. Please rephrase."}
            return {"agent": info, "clarify": {"kind": "clarification", "question": c["clarifying_question"],
                                               "options": list(c.get("options") or [])}}
        qid = c.get("query_id") if c.get("query_id") in tools.runs else tools.last_ok
        if qid is None:
            return {"agent": info, "failure": "I could not get a result that answers this question. "
                                              "Please rephrase it or narrow it down."}
        caution = None
        if ended != "finished":  # out of steps: answer with the last good result, and say so
            caution = {"answers_question": False, "caution": True, "source": "agent",
                       "problem": "The analysis ran out of steps before it could confirm this result."}
        return {**self.result_update(state, session_id, tools.runs[qid], c, tools.attempts),
                "agent": {**info, "query_id": qid}, "review": caution}

    def result_update(self, state: GraphState, session_id: str, q: QueryOut, c: dict[str, Any],
                      attempts: int) -> dict[str, Any]:
        """The same state an executed query leaves, so ``format_answer`` and follow-ups work unchanged."""
        from nl2sql_api.graph.nodes import _aggregates

        ref = self.nodes.d.results.save(session_id, state["request_id"], {
            "columns": q.columns, "rows": q.rows, "row_count": q.row_count, "truncated": q.truncated,
            "sql": q.sql, "as_of": q.as_of, "data_through": q.data_through, "data_mode": q.data_mode})
        grounding = state.get("grounding") or {}
        assumptions = [*c.get("assumptions", []), *([c["fallback_note"]] if c.get("fallback_note") else [])]
        return {
            "sql": q.sql, "attempts": max(1, attempts), "db_error": None, "validation": None,
            "generation": {"sql": q.sql, "objects_used": q.objects or grounding.get("objects", []),
                           "metrics_used": grounding.get("metrics", []), "assumptions": assumptions},
            "result": {
                "kind": "query", "columns": q.columns, "row_count": q.row_count, "truncated": q.truncated,
                "row_cap": q.row_cap, "sql": q.sql, "as_of": q.as_of, "data_through": q.data_through,
                "data_mode": q.data_mode, "objects": q.objects, "warnings": [w.message for w in q.warnings],
                "preview": q.rows[: self.s.ANSWER_PREVIEW_ROWS], "aggregates": _aggregates(q.columns, q.rows),
                "result_ref": ref},
        }
