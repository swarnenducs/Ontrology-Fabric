"""The workflow's nodes and routers (plan.md §11).

Nodes never raise for expected outcomes: an LLM or MCP failure becomes ``failure`` (a user-safe reason) and
the turn ends in ``respond_failure``; NOT_DOCUMENTED ends in ``respond_not_documented``. Every turn ends in
``log_turn``, which appends the answer to the conversation and writes the turn log.

Values the workflow passes on (objects, formulas, filters, as-of dates) come from the MCP server's output,
never from the model's own text, so the grounding trace shows what actually ran.
"""
from __future__ import annotations

import base64
import hashlib
import logging
import re
import time
import uuid
from dataclasses import dataclass
from typing import Any, Protocol

from langchain_core.messages import AIMessage, HumanMessage, RemoveMessage
from langchain_core.runnables import RunnableConfig
from langgraph.types import interrupt

from nl2sql_api.config import Settings
from nl2sql_api.graph.answer_payload import (
    blocks_from_result,
    file_block,
    make_payload,
    notice_block,
    payload_status_for,
    text_block,
)
from nl2sql_api.graph.context import (
    compaction_payload,
    history_tokens,
    history_window,
    plan_compaction,
    request_id_of,
    text_of,
)
from nl2sql_api.graph.mcp_gateway import McpError, McpGateway
from nl2sql_api.graph.results import ResultStore, ResultStoreError
from nl2sql_api.graph.state import TURN_DEFAULTS, GraphState, TurnResult
from nl2sql_api.graph.store import TurnStore
from nl2sql_api.graph.tokens import TokenCounter
from nl2sql_api.paths import path_segment
from nl2sql_api.prompts.models import GroundingTrace
from nl2sql_api.prompts.prompt_registry import get_prompt
from nl2sql_api.prompts.runner import StructuredLLM

log = logging.getLogger(__name__)

MAX_EXPORT_RESULTS = 10  # most recent results offered to the document planner
MAX_DESCRIBE_CANDIDATES = 5
_STOP = {"what", "does", "do", "is", "are", "the", "a", "an", "mean", "means", "meaning", "of", "define", "explain",
         "describe", "tell", "me", "about", "code", "term", "please", "in", "this", "that", "for", "and", "or", "to"}
_DESCRIBE_PHRASE = re.compile(r"(?:what\s+(?:does|do|is|are)|define|explain|describe|meaning\s+of)\s+(?:the\s+)?"
                              r"(?:meaning\s+of\s+)?(?:the\s+)?(?:code\s+|term\s+)?(.+?)(?:\s+mean[s]?)?\s*[?.!]*$",
                              re.IGNORECASE)
_HISTORY = re.compile(r"\b(history|historical|previous versions?|past versions?|all versions|version history|"
                      r"as (it )?was|changed over time)\b", re.IGNORECASE)
_CALENDAR = re.compile(r"\b(calendar|this (year|month|quarter|week)|year[- ]to[- ]date|ytd|month[- ]to[- ]date|mtd|"
                       r"today|yesterday|current (year|month|quarter))\b", re.IGNORECASE)


@dataclass
class Deps:
    settings: Settings
    llm: StructuredLLM
    mcp: McpGateway
    store: TurnStore
    results: ResultStore
    counter: TokenCounter
    summaries: SessionSummarizer | None = None

    @property
    def data_mode(self) -> str:
        return "local_mirror" if self.settings.is_local else "fabric"


class SessionSummarizer(Protocol):
    def summarize(self, session_id: str, trigger: str, *, wait: bool = True) -> Any: ...


class _Failed(Exception):
    """Internal: stop the node and end the turn with this user-safe reason."""


def grounding_flags(question: str, grounding: dict[str, Any] | None) -> dict[str, bool]:
    """What the question asked for where it changes a validator lint (MCP ``GroundingFlags``)."""
    g = grounding or {}
    mapped = " ".join(t.get("mapped_to", "") for t in g.get("business_terms", [])).lower()
    return {
        "history_requested": bool(_HISTORY.search(question)),
        "calendar_window_requested": bool(_CALENDAR.search(question)),
        "agreement_price_requested": "agreement price" in mapped or "agreement price" in question.lower()
        or "agreement_product_price_per_ea" in g.get("metrics", []),
    }


def _aggregates(columns: list[str], rows: list[list[Any]]) -> list[dict[str, Any]]:
    out = []
    for j, col in enumerate(columns):
        values = [r[j] for r in rows if r[j] is not None]
        if values and all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in values):
            out.append({"column": col, "count": len(values), "min": min(values), "max": max(values),
                        "sum": round(sum(values), 6)})
    return out


class Nodes:
    def __init__(self, deps: Deps) -> None:
        self.d = deps
        self.s = deps.settings
        # request_id -> call entries. Survives LangGraph's per-node context.run (ContextVar does not).
        self._call_bags: dict[str, list[dict[str, Any]]] = {}

    def turn_calls(self, request_id: str | None) -> list[dict[str, Any]]:
        if not request_id:
            return []
        return list(self._call_bags.get(request_id) or [])

    def _reset_calls(self, request_id: str) -> None:
        self._call_bags[request_id] = []

    def _record_call(self, request_id: str | None, kind: str, name: str, started: float, *,
                     status: str = "ok", error: str | None = None) -> None:
        if not request_id:
            return
        bag = self._call_bags.setdefault(request_id, [])
        bag.append({
            "seq": len(bag) + 1,
            "kind": kind,
            "name": name,
            "duration_ms": max(0, int((time.perf_counter() - started) * 1000)),
            "status": status,
            "error": error,
        })

    # ------------------------------------------------------------------ helpers
    @staticmethod
    def _ids(config: RunnableConfig) -> tuple[str, str]:
        conf = (config or {}).get("configurable", {})
        session_id, user_id = conf.get("thread_id"), conf.get("user_id")
        if not session_id or not user_id:
            raise ValueError("the workflow needs configurable.thread_id (session id) and configurable.user_id")
        return session_id, user_id

    def _llm(self, state: GraphState, prompt: str, payload: dict[str, Any]):
        rid = state.get("request_id")
        started = time.perf_counter()
        try:
            out = self.d.llm.invoke(prompt, payload, get_prompt(prompt).output_model)
            self._record_call(rid, "llm", prompt, started)
            return out
        except Exception as exc:  # timeout, rate limit, malformed output: the turn ends with a clear message
            name = type(exc).__name__
            self._record_call(rid, "llm", prompt, started, status="error", error=name)
            log.warning("prompt %s failed: %s", prompt, name)
            text = f"{name}: {exc}".lower()
            if "ratelimit" in name.lower() or "rate limit" in text or "429" in text:
                raise _Failed(
                    "The language model is rate-limited right now (provider 429). "
                    "Wait a minute and try again, or raise your API quota."
                ) from exc
            if "authentication" in text or "unauthorized" in text or "invalid api key" in text or "401" in text:
                raise _Failed(
                    "The language model rejected the API key. Check LLM_API_KEY in api/.env."
                ) from exc
            if "timeout" in name.lower() or "timed out" in text:
                raise _Failed("The language model timed out. Please try again.") from exc
            raise _Failed("The language model did not give a usable answer. Please try again.") from exc

    def _window(self, state: GraphState) -> tuple[str, list[dict[str, str]]]:
        """History for a prompt: within budget, without the current question (sent separately)."""
        rid = state.get("request_id", "")
        return history_window(self.d.counter, state.get("running_summary"), state.get("messages", []),
                              self.s.CONTEXT_MAX_TOKENS, exclude_ids=frozenset({f"{rid}:q"}))

    def _mcp(self, state: GraphState, fn, *args):
        rid = state.get("request_id")
        name = getattr(fn, "__name__", None) or getattr(getattr(fn, "func", None), "__name__", None) or "mcp_call"
        started = time.perf_counter()
        try:
            out = fn(*args)
            self._record_call(rid, "mcp", name, started)
            return out
        except McpError as exc:
            detail = f"{type(exc).__name__}: {str(exc)[:400]}"
            self._record_call(rid, "mcp", name, started, status="error", error=detail)
            raise _Failed(str(exc)) from exc

    # ------------------------------------------------------------------ manage_context (§9.4)
    def manage_context(self, state: GraphState, config: RunnableConfig) -> dict[str, Any]:
        session_id, user_id = self._ids(config)
        # A new turn gets a new request id: the caller's, or a fresh one when the state still holds the last
        # turn's (request ids are unique in the turn log).
        rid = state.get("request_id")
        history = list(state.get("messages", []))
        if not rid or any(request_id_of(m) == rid for m in history):
            rid = uuid.uuid4().hex
        self._reset_calls(rid)
        question = (state.get("question") or "").strip()
        summary = state.get("running_summary") or ""
        tokens = history_tokens(self.d.counter, summary, history)
        update: dict[str, Any] = {**TURN_DEFAULTS, "request_id": rid, "question": question,
                                  "started_at": time.time(), "context_tokens": tokens}
        removals: list[RemoveMessage] = []
        if tokens > self.s.compact_at_tokens:
            plan = plan_compaction(history, self.s.CONTEXT_KEEP_TURNS)
            if plan is not None:
                target = max(64, self.s.CONTEXT_MAX_TOKENS // 4)
                started = time.perf_counter()
                try:
                    payload = compaction_payload(self.d.counter, summary, plan.dropped, target,
                                                 self.s.CONTEXT_MAX_TOKENS)
                    out = self.d.llm.invoke("CONTEXT_COMPACTION_PROMPT", payload,
                                            get_prompt("CONTEXT_COMPACTION_PROMPT").output_model)
                    self._record_call(rid, "llm", "CONTEXT_COMPACTION_PROMPT", started)
                except Exception as exc:  # CM-20: never fail the turn; the window truncates, retry next turn
                    self._record_call(rid, "llm", "CONTEXT_COMPACTION_PROMPT", started, status="error",
                                      error=type(exc).__name__)
                    log.error("context compaction failed for session %s (%s); truncating this turn",
                              session_id, type(exc).__name__)
                    update["compaction_failed"] = True
                else:
                    new_summary = self.d.counter.truncate(out.running_summary, target)
                    after = history_tokens(self.d.counter, new_summary, plan.kept)
                    self.d.store.save_snapshot(session_id=session_id, user_id=user_id, summary_text=new_summary,
                                               tokens_before=tokens, tokens_after=after,
                                               covered_through_request_id=plan.covered_through_request_id)
                    removals = [RemoveMessage(id=m.id) for m in plan.dropped]
                    update.update(running_summary=new_summary, context_tokens=after, compaction_failed=False,
                                  compaction_count=(state.get("compaction_count") or 0) + 1)
        update["messages"] = [*removals, HumanMessage(question, id=f"{rid}:q", additional_kwargs={"request_id": rid})]
        return update

    # ------------------------------------------------------------------ intent
    def intent_router(self, state: GraphState) -> dict[str, Any]:
        if state.get("forced_intent"):
            return {"intent": state["forced_intent"], "export_formats": list(state.get("forced_formats") or [])}
        summary, turns = self._window(state)
        try:
            out = self._llm(state, "INTENT_ROUTER_PROMPT", {"question": state["question"], "running_summary": summary,
                                                     "recent_turns": turns, "has_results": bool(state.get("turn_results"))})
        except _Failed as f:
            return {"failure": str(f)}
        return {"intent": out.intent, "export_formats": list(out.export_formats)}

    # ------------------------------------------------------------------ grounding + clarification
    def ground_question(self, state: GraphState) -> dict[str, Any]:
        question = state["question"]
        try:
            res = self._mcp(state, self.d.mcp.resolve_ontology, question, _latest_clarifications(state.get("clarifications", [])))
            update: dict[str, Any] = {"mcp_context": res.context, "context_yaml": res.context_yaml, "clarify": None}
            if res.status == "not_documented":
                return {**update, "not_documented": res.not_documented or ["The request is not in the ontology."]}
            summary, turns = self._window(state)
            out = self._llm(state, "GROUNDING_PROMPT", {
                "question": question, "context_yaml": res.context_yaml, "data_mode": self.d.data_mode,
                "clarifications_given": _latest_clarifications(state.get("clarifications", [])),
                "running_summary": summary, "recent_turns": turns})
        except _Failed as f:
            return {"failure": str(f)}
        update["grounding"] = out.model_dump()
        if out.status == "not_documented":
            update["not_documented"] = [out.not_documented_reason or "Not documented in the ontology."]
        elif out.status == "needs_clarification":
            if (state.get("clarify_rounds") or 0) >= self.s.CLARIFY_MAX_ROUNDS:
                update["failure"] = "I still cannot tell what you mean after several clarifications. Please rephrase."
            else:
                update["clarify"] = {"kind": "clarification", "question": out.clarifying_question,
                                     "options": list(out.clarification_options)}
        return update

    def clarify(self, state: GraphState) -> dict[str, Any]:
        ask = state["clarify"] or {}
        rid = state["request_id"]
        reply = interrupt({"kind": ask.get("kind"), "question": ask.get("question"), "options": ask.get("options", []),
                           "request_id": rid})
        answer = str(reply.get("answer", "") if isinstance(reply, dict) else reply).strip() or "(no answer)"
        n = (state.get("clarify_rounds") or 0) + 1
        update: dict[str, Any] = {
            "clarify_rounds": n,
            "messages": [AIMessage(ask.get("question") or "", id=f"{rid}:c{n}:a", additional_kwargs={"request_id": rid}),
                         HumanMessage(answer, id=f"{rid}:c{n}:u", additional_kwargs={"request_id": rid})],
        }
        if ask.get("kind") == "clarification":
            update["clarifications"] = [_clarification(answer, ask, state)]
        return update

    # ------------------------------------------------------------------ data query
    def plan_strategy(self, state: GraphState) -> dict[str, Any]:
        grounding = state.get("grounding") or {}
        strategy = grounding.get("strategy") or "base_tables"
        if strategy == "curated_view":
            usable = {v.get("view") for v in (state.get("mcp_context") or {}).get("views", [])
                      if v.get("queryable") and (v.get("available_locally") or not self.s.is_local)}
            if not usable & set(grounding.get("objects", [])):
                strategy = "base_tables"
        return {"strategy": strategy, "grounding": {**grounding, "strategy": strategy}}

    def generate_sql(self, state: GraphState) -> dict[str, Any]:
        summary, turns = self._window(state)
        try:
            out = self._llm(state, "SQL_GENERATION_PROMPT", {
                "question": state["question"], "context_yaml": state.get("context_yaml") or "",
                "grounding": state.get("grounding") or {}, "row_cap": self.s.QUERY_ROW_CAP,
                "running_summary": summary, "recent_turns": turns})
        except _Failed as f:
            return {"failure": str(f)}
        return {"generation": out.model_dump(), "sql": out.sql, "attempts": (state.get("attempts") or 0) + 1,
                "validation": None, "db_error": None}

    def validate_sql(self, state: GraphState) -> dict[str, Any]:
        try:
            v = self._mcp(state, self.d.mcp.validate_sql, state["sql"], grounding_flags(state["question"], state.get("grounding")))
        except _Failed as f:
            return {"failure": str(f)}
        return {"validation": v.model_dump(),
                "issues_seen": [*state.get("issues_seen", []), *[e.model_dump() for e in v.errors]]}

    def execute_sql(self, state: GraphState, config: RunnableConfig) -> dict[str, Any]:
        session_id, _ = self._ids(config)
        try:
            q = self._mcp(state, self.d.mcp.execute_readonly_sql, state["sql"],
                          grounding_flags(state["question"], state.get("grounding")))
        except _Failed as f:
            return {"failure": str(f)}
        if q.status == "ok":
            ref = self.d.results.save(session_id, state["request_id"], {
                "columns": q.columns, "rows": q.rows, "row_count": q.row_count, "truncated": q.truncated,
                "sql": q.sql, "as_of": q.as_of, "data_through": q.data_through, "data_mode": q.data_mode})
            return {"result": {
                "kind": "query", "columns": q.columns, "row_count": q.row_count, "truncated": q.truncated,
                "row_cap": q.row_cap, "sql": q.sql, "as_of": q.as_of, "data_through": q.data_through,
                "data_mode": q.data_mode, "objects": q.objects, "warnings": [w.message for w in q.warnings],
                "preview": q.rows[: self.s.ANSWER_PREVIEW_ROWS], "aggregates": _aggregates(q.columns, q.rows),
                "result_ref": ref}, "db_error": None}
        if q.status == "invalid":
            return {"validation": {"status": "invalid", "errors": [e.model_dump() for e in q.errors], "warnings": []},
                    "issues_seen": [*state.get("issues_seen", []), *[e.model_dump() for e in q.errors]]}
        if q.status == "unsupported_locally":
            return {"failure": q.error or "The local mirror cannot run this query; it needs the Fabric Gold layer.",
                    "status": "unavailable"}
        return {"db_error": q.error or f"query {q.status}"}

    def correct_sql(self, state: GraphState) -> dict[str, Any]:
        validation = state.get("validation") or {}
        issues = validation.get("errors", []) if validation.get("status") == "invalid" else []
        attempt = (state.get("attempts") or 0) + 1
        try:
            out = self._llm(state, "SQL_CORRECTION_PROMPT", {
                "question": state["question"], "context_yaml": state.get("context_yaml") or "",
                "failed_sql": state.get("sql") or "", "validation_issues": issues, "db_error": state.get("db_error"),
                "attempt": attempt, "max_attempts": self.s.SQL_MAX_ATTEMPTS, "row_cap": self.s.QUERY_ROW_CAP})
        except _Failed as f:
            return {"failure": str(f)}
        return {"generation": out.model_dump(), "sql": out.sql, "attempts": attempt, "validation": None,
                "db_error": None}

    # ------------------------------------------------------------------ procedures
    def collect_params(self, state: GraphState) -> dict[str, Any]:
        ctx = state.get("mcp_context") or {}
        wanted = set((state.get("grounding") or {}).get("objects", []))
        procs = ctx.get("procedures", [])
        entry = next((p for p in procs if p.get("procedure") in wanted), procs[0] if procs else None)
        if entry is None:
            return {"not_documented": ["No documented procedure matches this request."], "clarify": None}
        if not entry.get("executable"):
            return {"procedure": entry, "clarify": None, "not_documented": [
                f"{entry['procedure']}: its parameters are not documented yet, so it cannot be run."]}
        summary, turns = self._window(state)
        current = [m for m in state.get("messages", []) if request_id_of(m) == state["request_id"]
                   and m.id != f"{state['request_id']}:q"]
        turns = turns + [t for t in ({"role": "user" if isinstance(m, HumanMessage) else "assistant",
                                      "content": text_of(m)} for m in current) if t not in turns]
        try:
            out = self._llm(state, "PROCEDURE_PARAM_PROMPT", {
                "question": state["question"], "procedure": entry["procedure"], "purpose": entry.get("purpose", ""),
                "parameters": entry.get("parameters", []), "running_summary": summary, "recent_turns": turns})
        except _Failed as f:
            return {"failure": str(f)}
        update: dict[str, Any] = {"procedure": entry, "clarify": None,
                                  "params": {p.name: p.value for p in out.parameters if p.value is not None}}
        if out.missing:
            if (state.get("clarify_rounds") or 0) >= self.s.CLARIFY_MAX_ROUNDS:
                update["failure"] = "Some required parameters are still missing: " + ", ".join(out.missing) + "."
            else:
                update["clarify"] = {"kind": "parameters", "question": out.clarifying_question, "options": [],
                                     "missing": list(out.missing)}
        return update

    def execute_procedure(self, state: GraphState, config: RunnableConfig) -> dict[str, Any]:
        session_id, _ = self._ids(config)
        name = state["procedure"]["procedure"]
        try:
            out = self._mcp(state, self.d.mcp.execute_documented_procedure, name, state.get("params") or {})
        except _Failed as f:
            return {"failure": str(f)}
        if out.status == "ok" and out.result_sets:
            first = out.result_sets[0]
            ref = self.d.results.save(session_id, state["request_id"], {
                "columns": first.columns, "rows": first.rows, "row_count": first.row_count,
                "truncated": first.truncated, "data_mode": out.data_mode,
                "result_sets": [s.model_dump() for s in out.result_sets]})
            return {"result": {
                "kind": "procedure", "columns": first.columns, "row_count": first.row_count,
                "truncated": first.truncated, "row_cap": None, "sql": None, "as_of": time.strftime("%Y-%m-%d"),
                "data_through": None, "data_mode": out.data_mode, "objects": [name], "warnings": (
                    [f"The procedure returned {len(out.result_sets)} result sets; the first is shown."]
                    if len(out.result_sets) > 1 else []),
                "preview": first.rows[: self.s.ANSWER_PREVIEW_ROWS],
                "aggregates": _aggregates(first.columns, first.rows), "result_ref": ref}}
        if out.status == "ok":
            return {"failure": f"{name} returned no result set.", "status": "failed"}
        if out.status == "not_documented":
            return {"not_documented": [out.message or f"{name} is not documented."]}
        if out.status == "unavailable_locally":
            return {"failure": out.message or "Procedures run only against the Fabric Gold layer.", "status": "unavailable"}
        if out.status == "invalid_parameters":
            detail = ", ".join([*(f"missing {m}" for m in out.missing), *(f"unknown {u}" for u in out.unknown)])
            return {"failure": f"The parameters were not accepted ({detail or out.message})."}
        return {"failure": out.message or f"The procedure did not finish ({out.status})."}

    # ------------------------------------------------------------------ answers
    def _trace(self, state: GraphState) -> GroundingTrace:
        res = state.get("result") or {}
        gen = state.get("generation") or {}
        ctx = state.get("mcp_context") or {}
        objects = res.get("objects") or gen.get("objects_used", [])
        metrics = gen.get("metrics_used", []) or (state.get("grounding") or {}).get("metrics", [])
        defs = [m.get("definition", {}) for m in ctx.get("metrics", []) if m.get("name") in metrics]
        short = {o.split(".")[-1] for o in objects}
        joins = [s.get("condition", "") for s in (ctx.get("join_plan") or {}).get("steps", [])
                 if s.get("condition") and sum(t in s["condition"] for t in short) >= 2]
        return GroundingTrace(
            objects=objects, metrics=metrics, formulas=[d["formula"] for d in defs if d.get("formula")],
            filters=[d["filter"] for d in defs if d.get("filter")], joins=joins,
            as_of=res.get("data_through") or res.get("as_of"), row_count=res.get("row_count"),
            truncated=bool(res.get("truncated")), data_mode=res.get("data_mode"), sql=res.get("sql"),
            caveats=[*gen.get("assumptions", []), *res.get("warnings", [])])

    def format_answer(self, state: GraphState) -> dict[str, Any]:
        res = state["result"]
        trace = self._trace(state)
        try:
            out = self._llm(state, "ANSWER_SYNTHESIS_PROMPT", {
                "question": state["question"], "trace": trace.model_dump(), "columns": res["columns"],
                "rows_preview": res["preview"], "row_count": res["row_count"], "truncated": res["truncated"],
                "aggregates": res["aggregates"]})
            prose = out.answer
        except _Failed:  # the data is there; answer without the model's prose
            prose = (f"The query returned {res['row_count']:,} row(s)"
                     f"{' (truncated at the row cap)' if res['truncated'] else ''}. See the table and the trace.")
        session_id = (res.get("result_ref") or "").partition("/")[0] or None
        # Prefer full stored rows (and multi-result-sets) when available for accurate shaping.
        stored: dict[str, Any] = {}
        if res.get("result_ref"):
            try:
                stored = self.d.results.load(res["result_ref"])
            except ResultStoreError:
                stored = {}
        columns = list(stored.get("columns") or res["columns"])
        rows = list(stored.get("rows") or res.get("preview") or [])
        result_sets = stored.get("result_sets")
        blocks = blocks_from_result(
            columns=columns, rows=rows, row_count=int(stored.get("row_count") or res["row_count"]),
            truncated=bool(stored.get("truncated") if "truncated" in stored else res["truncated"]),
            text=prose, session_id=session_id, request_id=state["request_id"],
            result_sets=[{**s, "columns": s.get("columns"), "rows": s.get("rows"),
                          "row_count": s.get("row_count"), "truncated": s.get("truncated")}
                         for s in result_sets] if result_sets else None)
        if trace.as_of:
            for b in blocks:
                if b.get("type") == "scalar" and not b.get("as_of"):
                    b["as_of"] = trace.as_of
        payload = make_payload(status="answer", request_id=state["request_id"], blocks=blocks,
                               as_of=trace.as_of, grounding_trace=trace.model_dump())
        # Flat ``answer`` stays the synthesis prose for older clients; UIs prefer ``payload.blocks``.
        ref = TurnResult(request_id=state["request_id"], question=state["question"], columns=res["columns"],
                         row_count=res["row_count"], truncated=res["truncated"], answer=prose,
                         trace=trace.model_dump(), result_ref=res["result_ref"])
        return {"answer": prose, "answer_payload": payload, "grounding_trace": trace.model_dump(),
                "status": "answered", "turn_results": [ref]}

    def describe_object(self, state: GraphState) -> dict[str, Any]:
        found = []
        try:
            for name in _describe_candidates(state["question"]):
                out = self._mcp(state, self.d.mcp.describe_object, name)
                if out.status == "ok":
                    found.extend(out.matches)
                    break
        except _Failed as f:
            return {"failure": str(f)}
        if not found:
            return {"not_documented": [f"'{state['question']}' is not described in the ontology."]}
        lines = []
        for m in found:
            head = f"**{m.name}** ({m.kind.replace('_', ' ')}{', ' + m.object if m.object and m.object != m.name else ''})"
            details = "; ".join(f"{k}: {v}" for k, v in m.definition.items() if v not in (None, "", [], {}))
            lines.append(f"- {head}: {details}" if details else f"- {head}")
        prose = "From the ontology:\n" + "\n".join(lines)
        trace = GroundingTrace(objects=sorted({m.object for m in found if m.object}), data_mode=self.d.data_mode,
                               caveats=["Answered from the ontology; no data was queried."])
        payload = make_payload(status="answer", request_id=state["request_id"], blocks=[text_block(prose)],
                               grounding_trace=trace.model_dump())
        return {"answer": prose, "answer_payload": payload, "status": "answered",
                "grounding_trace": trace.model_dump()}

    def respond_not_documented(self, state: GraphState, config: RunnableConfig) -> dict[str, Any]:
        session_id, user_id = self._ids(config)
        items = state.get("not_documented") or ["Not documented in the ontology."]
        self.d.store.add_backlog(session_id=session_id, user_id=user_id,
                                 items=[(item[:4000], f"question: {state['question']}"[:4000]) for item in items])
        reason = "\n".join(f"- {i}" for i in items)
        answer = ("NOT_DOCUMENTED: I can only answer from documented tables, views, metrics and codes, and this "
                  "request needs something that is not documented:\n" + reason +
                  "\nIt has been added to the ontology backlog for the data team.")
        message = ("This isn't documented in the Gold Layer ontology:\n" + reason +
                   "\nIt has been logged for the data team.")
        payload = make_payload(
            status="not_documented", request_id=state["request_id"],
            blocks=[notice_block("warning", "NOT_DOCUMENTED", "Not documented", message)])
        return {"answer": answer, "answer_payload": payload, "status": "not_documented"}

    def respond_failure(self, state: GraphState) -> dict[str, Any]:
        reason = state.get("failure")
        if not reason:
            validation = state.get("validation") or {}
            if validation.get("status") == "invalid":
                issues = "; ".join(e.get("message", "") for e in validation.get("errors", [])[:3])
                reason = (f"I could not write a query that passes the safety and ontology checks in "
                          f"{state.get('attempts') or 0} attempts. Last issues: {issues}")
            elif state.get("db_error"):
                reason = (f"The query failed {state.get('attempts') or 0} times; the last error was: "
                          f"{state['db_error']}")
            else:
                reason = "I could not answer this request."
        status = state.get("status") or "failed"
        level = "info" if status == "unavailable" else "error"
        code = "UNAVAILABLE" if status == "unavailable" else "FAILED"
        title = "Available only in the Azure environment" if status == "unavailable" else "Could not answer"
        payload = make_payload(
            status=payload_status_for(status), request_id=state["request_id"],
            blocks=[notice_block(level, code, title, reason)])
        return {"answer": reason, "answer_payload": payload, "status": status}

    # ------------------------------------------------------------------ exports
    def plan_document(self, state: GraphState) -> dict[str, Any]:
        refs = list(state.get("turn_results", []))
        wanted = state.get("export_request_ids")
        refs = [r for r in refs if r["request_id"] in wanted] if wanted else refs[-MAX_EXPORT_RESULTS:]
        if not refs:
            return {"failure": "There are no results in this session to export yet. Ask a data question first."}
        formats = state.get("export_formats") or ["pdf"]
        try:
            spec = self._llm(state, "DOCUMENT_PLANNER_PROMPT", {
                "request": state["question"], "format": formats[0],
                "results": [{k: r[k] for k in ("request_id", "question", "columns", "row_count", "answer", "trace")}
                            for r in refs]})
        except _Failed as f:
            return {"failure": str(f)}
        known = {r["request_id"] for r in refs}
        used = {s.request_id for s in spec.sections if s.request_id} | {m.request_id for m in spec.definitions_and_method}
        if not used <= known:
            return {"failure": "The report plan referred to results that do not exist in this session."}
        return {"generation": {"document": spec.model_dump(), "formats": formats}}

    def _render(self, state: GraphState, config: RunnableConfig, fmt: str) -> dict[str, Any]:
        session_id, user_id = self._ids(config)
        plan = (state.get("generation") or {})["document"]
        refs = {r["request_id"]: r for r in state.get("turn_results", [])}
        wanted = sorted({s["request_id"] for s in plan["sections"] if s.get("request_id")}
                        | {m["request_id"] for m in plan["definitions_and_method"]})
        try:
            results = []
            for rid in wanted:
                stored = self.d.results.load(refs[rid]["result_ref"])
                results.append({"request_id": rid, "columns": stored["columns"], "rows": stored["rows"],
                                "row_count": stored.get("row_count"), "truncated": bool(stored.get("truncated"))})
            file = self._mcp(state, self.d.mcp.generate_report, fmt, plan, results)
        except ResultStoreError:
            return {"failure": "A stored result needed for this report is no longer available."}
        except _Failed as f:
            return {"failure": str(f)}
        content = base64.b64decode(file.content_base64)
        if len(content) != file.size_bytes or hashlib.sha256(content).hexdigest() != file.sha256:
            return {"failure": "The report file arrived damaged. Please try again."}
        file_id = str(uuid.uuid4())
        rel_path = f"{path_segment(user_id)}/{path_segment(session_id)}/{file_id}.{fmt}"  # SEC-08 layout
        target = self.s.resolve(self.s.EXPORTS_DIR) / rel_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
        self.d.store.save_export(file_id=file_id, session_id=session_id, user_id=user_id, request_ids=wanted, fmt=fmt,
                                 rel_path=rel_path)
        info = {"file_id": file_id, "format": fmt, "file_name": file.file_name, "size_bytes": file.size_bytes,
                "pages": file.pages, "request_ids": wanted, "turn": state["request_id"]}
        line = f"Your {fmt.upper()} report is ready: {file.file_name} ({file.pages} pages)."
        answer = f"{state['answer']}\n{line}" if state.get("answer") else line
        prev = dict(state.get("answer_payload") or {})
        blocks = list(prev.get("blocks") or ([text_block(state["answer"])] if state.get("answer") else []))
        blocks.append(file_block(info))
        blocks.append(text_block(line))
        payload = make_payload(status="answer", request_id=state["request_id"], blocks=blocks,
                               as_of=prev.get("as_of"), grounding_trace=state.get("grounding_trace") or prev.get("grounding_trace"),
                               files=[info])
        return {"files": [info], "answer": answer, "answer_payload": payload, "status": "exported"}

    def call_ppt_mcp(self, state: GraphState, config: RunnableConfig) -> dict[str, Any]:
        return self._render(state, config, "pptx")

    def call_pdf_mcp(self, state: GraphState, config: RunnableConfig) -> dict[str, Any]:
        return self._render(state, config, "pdf")

    # ------------------------------------------------------------------ end of session
    def summarize_session(self, state: GraphState, config: RunnableConfig) -> dict[str, Any]:
        """The end-of-session trigger from chat ("end session"); the same idempotent service as the API's end
        route, so both give one summary (SUM-02, SUM-20)."""
        session_id, _ = self._ids(config)
        if self.d.summaries is None:  # wiring without the services: report it as not written
            log.error("no summary service configured; session %s was not summarised", session_id)
            return {"generation": {"summary_status": "failed"}}
        result = self.d.summaries.summarize(session_id, "end")
        if result is None:
            return {"generation": {"empty": True}}
        return {"generation": {"summary_status": result.status, "summary_text": result.summary_text}}

    def save_summary(self, state: GraphState) -> dict[str, Any]:
        gen = state.get("generation") or {}
        if gen.get("empty"):  # sessions with no turns get no summary (plan.md §9.4)
            prose = "This session has no questions yet, so there is nothing to summarize."
            payload = make_payload(status="answer", request_id=state["request_id"], blocks=[text_block(prose)])
            return {"answer": prose, "answer_payload": payload, "status": "summarized"}
        if gen.get("summary_status") == "done":
            prose = gen["summary_text"]
            payload = make_payload(status="answer", request_id=state["request_id"], blocks=[text_block(prose)])
            return {"answer": prose, "answer_payload": payload, "status": "summarized"}
        prose = ("The session summary could not be written right now; it is marked as pending and "
                 "will be retried.")
        payload = make_payload(status="error", request_id=state["request_id"],
                               blocks=[notice_block("warning", "SUMMARY_PENDING", "Summary pending", prose)])
        return {"answer": prose, "answer_payload": payload, "status": "failed"}

    # ------------------------------------------------------------------ log_turn
    def log_turn(self, state: GraphState, config: RunnableConfig) -> dict[str, Any]:
        session_id, user_id = self._ids(config)
        rid = state["request_id"]
        answer = state.get("answer") or ""
        payload = state.get("answer_payload")
        res = state.get("result") or {}
        gen = state.get("generation") or {}
        grounding = state.get("grounding") or {}
        self.d.store.log_turn(session_id=session_id, user_id=user_id, request_id=rid, question=state["question"], fields={
            "intent": state.get("intent"),
            "grounding_status": "not_documented" if state.get("status") == "not_documented" else grounding.get("status"),
            "strategy": state.get("strategy"),
            "objects_used": res.get("objects") or gen.get("objects_used") or grounding.get("objects", []),
            "metrics_used": gen.get("metrics_used") or grounding.get("metrics", []),
            "sql": state.get("sql"), "answer": answer, "result_ref": res.get("result_ref"),
            "dialect": ("sqlite" if self.s.is_local else "tsql") if state.get("sql") else None,
            "app_env": "local" if self.s.is_local else "azure", "validation_issues": state.get("issues_seen", []),
            "attempts": state.get("attempts") or 0, "row_count": res.get("row_count"),
            "as_of": res.get("data_through") or res.get("as_of"),
            "latency_ms": int((time.time() - (state.get("started_at") or time.time())) * 1000),
            "call_log": state.get("call_log") or self.turn_calls(rid)})
        kwargs: dict[str, Any] = {"request_id": rid}
        if payload:
            kwargs["answer_payload"] = payload
        calls = state.get("call_log") or self.turn_calls(rid)
        self._call_bags.pop(rid, None)
        return {"messages": [AIMessage(answer, id=f"{rid}:a", additional_kwargs=kwargs)],
                "call_log": calls}


# ---------------------------------------------------------------------- routers


def route_intent(state: GraphState) -> str:
    if state.get("failure"):
        return "respond_failure"
    intent = state.get("intent")
    if intent in ("data_query", "procedure_call"):
        return "ground_question"
    if intent == "describe_object":
        return "describe_object"
    if intent in ("export_ppt", "export_pdf"):
        return "plan_document"
    return "summarize_session"


def route_grounding(state: GraphState) -> str:
    if state.get("failure"):
        return "respond_failure"
    if state.get("not_documented"):
        return "respond_not_documented"
    if state.get("clarify"):
        return "clarify"
    if state.get("intent") == "procedure_call" or (state.get("grounding") or {}).get("strategy") == "procedure":
        return "collect_params"
    return "plan_strategy"


def route_clarify(state: GraphState) -> str:
    return "collect_params" if (state.get("clarify") or {}).get("kind") == "parameters" else "ground_question"


def route_generated(state: GraphState) -> str:
    return "respond_failure" if state.get("failure") else "validate_sql"


def route_validation(state: GraphState, max_attempts: int) -> str:
    if state.get("failure"):
        return "respond_failure"
    if (state.get("validation") or {}).get("status") == "ok":
        return "execute_sql"
    return "correct_sql" if (state.get("attempts") or 0) < max_attempts else "respond_failure"


def route_execution(state: GraphState, max_attempts: int) -> str:
    if state.get("failure"):
        return "respond_failure"
    if state.get("result"):
        return "format_answer"
    return "correct_sql" if (state.get("attempts") or 0) < max_attempts else "respond_failure"


def route_params(state: GraphState) -> str:
    if state.get("failure"):
        return "respond_failure"
    if state.get("not_documented"):
        return "respond_not_documented"
    return "clarify" if state.get("clarify") else "execute_procedure"


def route_procedure(state: GraphState) -> str:
    if state.get("result"):
        return "format_answer"
    if state.get("not_documented"):
        return "respond_not_documented"
    return "respond_failure"


def route_describe(state: GraphState) -> str:
    if state.get("failure"):
        return "respond_failure"
    return "respond_not_documented" if state.get("not_documented") else "log_turn"


def route_document(state: GraphState) -> str:
    if state.get("failure"):
        return "respond_failure"
    return "call_ppt_mcp" if "pptx" in (state.get("generation") or {}).get("formats", []) else "call_pdf_mcp"


def route_after_ppt(state: GraphState) -> str:
    if state.get("failure"):
        return "respond_failure"
    return "call_pdf_mcp" if "pdf" in (state.get("generation") or {}).get("formats", []) else "log_turn"


def route_after_pdf(state: GraphState) -> str:
    return "respond_failure" if state.get("failure") else "log_turn"


# ---------------------------------------------------------------------- helpers


def _latest_clarifications(items: list[dict[str, str]]) -> list[dict[str, str]]:
    """One meaning per term, the most recent winning (a user may change their mind)."""
    latest: dict[str, dict[str, str]] = {}
    for c in items:
        latest[c["term"].casefold()] = c
    return list(latest.values())


def _clarification(answer: str, ask: dict[str, Any], state: GraphState) -> dict[str, str]:
    """Map the user's reply to an ambiguity topic of the context (what retrieval matches on)."""
    reply = answer.casefold()
    for amb in (state.get("mcp_context") or {}).get("ambiguities", []):
        for option in (amb.get("options") or {}):
            if option.casefold() == reply or option.casefold() in reply:
                return {"term": amb["topic"][:200], "meaning": option[:500]}
    terms = (state.get("grounding") or {}).get("business_terms", [])
    ambiguities = (state.get("mcp_context") or {}).get("ambiguities", [])
    term = terms[0]["term"] if terms else ambiguities[0]["topic"] if ambiguities else "clarification"
    return {"term": term[:200], "meaning": answer[:500]}


def _describe_candidates(question: str) -> list[str]:
    out: list[str] = []
    m = _DESCRIBE_PHRASE.search(question.strip())
    if m:
        out.append(m.group(1).strip(" '\"`"))
    words = [w.strip(".,;:?!'\"`") for w in question.split()]
    words = [w for w in words if len(w) >= 2 and w.casefold() not in _STOP]
    # identifiers first: codes (ZBGP), snake_case and schema-qualified names
    words.sort(key=lambda w: not (w.isupper() or "_" in w or "." in w))
    for w in words:
        if w and w not in out:
            out.append(w)
    return out[:MAX_DESCRIBE_CANDIDATES]
