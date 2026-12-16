"""The LangGraph workflow (plan.md §11) and a small runner for the services.

``build_graph(deps)`` wires the nodes; ``Workflow`` compiles it with the environment's checkpointer
(``get_checkpointer``: SqliteSaver locally, MSSQLCheckpointSaver on Azure SQL) and runs one turn per call.
``thread_id`` is the session id, so a clarification or parameter question pauses the graph with
``interrupt()`` and ``resume`` continues the same turn.

Deviations from the diagram (both deliberate): ``describe_object`` has its own branch (answered from the
ontology, golden Q13), and every branch ends in ``log_turn`` so exports and session ends are logged too.
"""
from __future__ import annotations

import inspect
from dataclasses import dataclass, field
from functools import partial
from typing import Any, Callable

from langchain_core.messages import RemoveMessage
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command

from nl2sql_api.config import Settings
from nl2sql_api.graph import nodes as n
from nl2sql_api.graph.context import history_tokens, request_id_of
from nl2sql_api.graph import flow_logging
from nl2sql_api.graph.nodes import Deps, Nodes
from nl2sql_api.graph.state import GraphState


def _sync_call_log(nd: Nodes, fn, *, node_name: str):
    """After each node, copy the per-turn call bag onto state so SSE / log_turn see the full list.

    Preserve the original signature so LangGraph still injects ``RunnableConfig`` when the node
    declares it (a shared ``config: Any = None`` wrapper would leave config unset).
    When ``EXTENSIVE_LOGGING`` is on, also emit ``prev --> node_name`` flow lines.
    """
    from langchain_core.runnables import RunnableConfig

    takes_config = "config" in inspect.signature(fn).parameters

    def _attach(state: GraphState, out: Any) -> Any:
        if isinstance(out, dict):
            rid = out.get("request_id") or state.get("request_id")
            calls = nd.turn_calls(rid) or list(out.get("call_log") or state.get("call_log") or [])
            return {**out, "call_log": calls}
        return out

    def _after(state: GraphState, out: Any) -> Any:
        attached = _attach(state, out)
        rid = None
        if isinstance(attached, dict):
            rid = attached.get("request_id")
        flow_logging.ensure_turn(
            request_id=rid or state.get("request_id"), enabled=bool(nd.s.EXTENSIVE_LOGGING))
        return attached

    if takes_config:
        def wrapped(state: GraphState, config: RunnableConfig) -> Any:
            flow_logging.ensure_turn(
                request_id=state.get("request_id"), enabled=bool(nd.s.EXTENSIVE_LOGGING))
            flow_logging.step(node_name, kind="node")
            return _after(state, fn(state, config))
        return wrapped

    def wrapped_state_only(state: GraphState) -> Any:
        flow_logging.ensure_turn(
            request_id=state.get("request_id"), enabled=bool(nd.s.EXTENSIVE_LOGGING))
        flow_logging.step(node_name, kind="node")
        return _after(state, fn(state))

    return wrapped_state_only


def build_graph(deps: Deps) -> StateGraph:
    nd = Nodes(deps)
    max_attempts = deps.settings.SQL_MAX_ATTEMPTS
    g = StateGraph(GraphState)
    for name in ("manage_context", "build_turn_context", "intent_router", "ground_question", "clarify",
                 "plan_strategy", "generate_sql", "validate_sql", "correct_sql", "execute_sql", "review_result",
                 "format_answer",
                 "collect_params", "execute_procedure", "describe_object", "respond_not_documented", "respond_failure",
                 "plan_document", "call_ppt_mcp", "call_pdf_mcp", "summarize_session", "save_summary", "log_turn",
                 "resolve_target_turn", "explain_turn", "result_followup", "rewrite_standalone", "help_answer",
                 "draft_email", "full_results"):
        g.add_node(name, _sync_call_log(nd, getattr(nd, name), node_name=name))
    agent = deps.settings.ANALYST_AGENT_ENABLED
    if agent:  # only in the graph when switched on, so the classic graph (and its edge coverage) is unchanged
        g.add_node("analyst_agent", _sync_call_log(nd, nd.analyst_agent, node_name="analyst_agent"))
    g._nl2sql_nodes = nd  # type: ignore[attr-defined]  # for TurnOutcome.calls after interrupt

    g.add_edge(START, "manage_context")
    g.add_edge("manage_context", "build_turn_context")
    g.add_edge("build_turn_context", "intent_router")
    g.add_conditional_edges("intent_router", n.route_intent,
                            ["ground_question", "describe_object", "plan_document", "summarize_session",
                             "respond_failure", "resolve_target_turn", "help_answer"])
    g.add_conditional_edges("resolve_target_turn", n.route_after_resolve,
                            ["explain_turn", "result_followup", "rewrite_standalone", "draft_email", "full_results",
                             "log_turn"])
    g.add_edge("explain_turn", "log_turn")
    g.add_edge("draft_email", "log_turn")
    g.add_edge("full_results", "log_turn")
    g.add_conditional_edges("result_followup", n.route_after_result_followup,
                            ["log_turn", "ground_question"])
    g.add_edge("rewrite_standalone", "ground_question")
    g.add_edge("help_answer", "log_turn")
    g.add_conditional_edges("ground_question", partial(n.route_grounding, agent=agent),
                            ["clarify", "respond_not_documented", "collect_params",
                             "analyst_agent" if agent else "plan_strategy", "respond_failure"])
    if agent:
        g.add_conditional_edges("analyst_agent", n.route_agent,
                                ["format_answer", "respond_not_documented", "clarify", "respond_failure"])
    g.add_conditional_edges("clarify", n.route_clarify, ["ground_question", "collect_params"])
    g.add_edge("plan_strategy", "generate_sql")
    g.add_conditional_edges("generate_sql", n.route_generated, ["validate_sql", "respond_failure"])
    g.add_conditional_edges("validate_sql", partial(n.route_validation, max_attempts=max_attempts),
                            ["execute_sql", "correct_sql", "respond_failure"])
    g.add_conditional_edges("correct_sql", n.route_generated, ["validate_sql", "respond_failure"])
    g.add_conditional_edges("execute_sql", partial(n.route_execution, max_attempts=max_attempts),
                            ["review_result", "correct_sql", "respond_failure"])
    g.add_conditional_edges("review_result", n.route_review, ["format_answer", "correct_sql"])
    g.add_edge("format_answer", "log_turn")
    g.add_conditional_edges("collect_params", n.route_params,
                            ["clarify", "execute_procedure", "respond_not_documented", "respond_failure"])
    g.add_conditional_edges("execute_procedure", n.route_procedure,
                            ["format_answer", "respond_not_documented", "respond_failure"])
    g.add_conditional_edges("describe_object", n.route_describe,
                            ["log_turn", "respond_not_documented", "respond_failure"])
    g.add_conditional_edges("plan_document", n.route_document, ["call_ppt_mcp", "call_pdf_mcp", "respond_failure"])
    g.add_conditional_edges("call_ppt_mcp", n.route_after_ppt, ["call_pdf_mcp", "log_turn", "respond_failure"])
    g.add_conditional_edges("call_pdf_mcp", n.route_after_pdf, ["log_turn", "respond_failure"])
    g.add_edge("summarize_session", "save_summary")
    g.add_edge("save_summary", "log_turn")
    g.add_edge("respond_not_documented", "log_turn")
    g.add_edge("respond_failure", "log_turn")
    g.add_edge("log_turn", END)
    return g


@dataclass
class TurnOutcome:
    request_id: str
    status: str  # answered | not_documented | failed | unavailable | exported | summarized | needs_input | cancelled
    answer: str | None
    question: dict[str, Any] | None = None  # the pending clarification / parameter question
    trace: dict[str, Any] | None = None
    files: list[dict[str, Any]] = field(default_factory=list)
    payload: dict[str, Any] | None = None  # typed blocks envelope (§5.6)
    context_tokens: int | None = None
    calls: list[dict[str, Any]] = field(default_factory=list)  # underlying LLM/MCP calls this turn


class Workflow:
    def __init__(self, deps: Deps, checkpointer: BaseCheckpointSaver) -> None:
        self.deps = deps
        built = build_graph(deps)
        self.nodes: Nodes = getattr(built, "_nl2sql_nodes")
        self.graph = built.compile(checkpointer=checkpointer)

    @staticmethod
    def config(session_id: str, user_id: str) -> dict[str, Any]:
        return {"configurable": {"thread_id": session_id, "user_id": user_id}}

    def pending(self, session_id: str, user_id: str) -> dict[str, Any] | None:
        """The question the session is waiting on, if the last turn paused at an interrupt."""
        snap = self.graph.get_state(self.config(session_id, user_id))
        return snap.interrupts[0].value if snap.interrupts else None

    def run_turn(self, session_id: str, user_id: str, question: str, request_id: str | None = None,
                 on_step: Callable[[str], None] | None = None, *, forced_intent: str | None = None,
                 export_formats: list[str] | None = None, export_request_ids: list[str] | None = None,
                 should_stop: Callable[[], bool] | None = None) -> TurnOutcome:
        # The forced fields are always written (None by default) so a value never leaks into the next turn.
        payload: dict[str, Any] = {"question": question, "forced_intent": forced_intent,
                                   "forced_formats": export_formats, "export_request_ids": export_request_ids}
        if request_id:
            payload["request_id"] = request_id
        return self._run(payload, session_id, user_id, on_step, should_stop)

    def resume(self, session_id: str, user_id: str, answer: str,
               on_step: Callable[[str], None] | None = None,
               should_stop: Callable[[], bool] | None = None) -> TurnOutcome:
        return self._run(Command(resume={"answer": answer}), session_id, user_id, on_step, should_stop)

    def window_tokens(self, state: dict[str, Any]) -> int:
        """What the next turn will carry: the running summary and the messages kept now, this turn included.
        (The state's ``context_tokens`` is measured at the start of a turn, for the compaction decision.)"""
        return history_tokens(self.deps.counter, state.get("running_summary"), state.get("messages", []))

    def _run(self, payload: Any, session_id: str, user_id: str, on_step: Callable[[str], None] | None,
             should_stop: Callable[[], bool] | None = None) -> TurnOutcome:
        """``on_step(node)`` is called after each node (progress for the streaming API).

        ``should_stop()`` is checked after each node; when it says yes the turn ends there and is discarded
        (see ``_discard``), so a stopped question never reaches the history the next turn reads.
        """
        stopped = answered = False
        rid = payload.get("request_id") if isinstance(payload, dict) else None
        extensive = bool(self.deps.settings.EXTENSIVE_LOGGING)
        flow_logging.begin_turn(request_id=rid, enabled=extensive)
        config = self.config(session_id, user_id)
        snap = None
        state: dict[str, Any] = {}
        if should_stop is not None:
            self.nodes.stop_checks[session_id] = should_stop  # long nodes (the agent) check it between steps
        try:
            for chunk in self.graph.stream(payload, config, stream_mode="updates"):
                if on_step is not None:
                    for node in chunk:
                        if node != "__interrupt__":
                            on_step(node)
                # Once a step has produced the outcome, only saving is left: finish rather than leave a
                # stored result or file behind for a turn that is not in the history.
                answered = answered or any(isinstance(u, dict) and u.get("status") for u in chunk.values())
                if should_stop is not None and not answered and should_stop():
                    stopped = True
                    break
            snap = self.graph.get_state(config)
            state = snap.values
        finally:
            self.nodes.stop_checks.pop(session_id, None)
            chain = flow_logging.end_turn()
            if extensive and chain:
                flow_logging.log.info(
                    "flow rid=%s  path: %s",
                    state.get("request_id") or rid or "-",
                    flow_logging.format_chain(chain),
                )
        assert snap is not None
        if stopped and snap.next:  # a stop after the last step changes nothing: the answer is complete
            rid = state.get("request_id") or rid
            self._discard(config, state, rid)
            return TurnOutcome(request_id=rid, status="cancelled", answer=None,
                               context_tokens=self.window_tokens(self.graph.get_state(config).values),
                               calls=list(self.nodes.turn_calls(rid)) if rid else [])
        if snap.interrupts:
            from nl2sql_api.graph.answer_payload import clarification_block, make_payload, payload_status_for
            q = snap.interrupts[0].value or {}
            payload = make_payload(
                status=payload_status_for("needs_input"), request_id=state["request_id"],
                blocks=[clarification_block(q.get("question") or "Could you clarify?", q.get("options") or [],
                                            kind=q.get("kind"), allow_free_text=True)])
            rid = state["request_id"]
            calls = list(state.get("call_log") or self.nodes.turn_calls(rid))
            return TurnOutcome(request_id=rid, status="needs_input", answer=None,
                               question=q, payload=payload, context_tokens=self.window_tokens(state), calls=calls)
        rid = state["request_id"]
        files = [f for f in state.get("files", []) if f.get("turn") == rid]
        calls = list(state.get("call_log") or self.nodes.turn_calls(rid))
        return TurnOutcome(request_id=rid, status=state.get("status") or "failed",
                           answer=state.get("answer"), trace=state.get("grounding_trace"), files=files,
                           payload=state.get("answer_payload"), context_tokens=self.window_tokens(state),
                           calls=calls)


    def _discard(self, config: dict[str, Any], state: dict[str, Any], rid: str | None) -> None:
        """Drop a stopped turn: remove its messages and close the run, so the session's next question
        starts clean and later answers never see the half-answered one."""
        remove = [RemoveMessage(id=m.id) for m in state.get("messages", []) if rid and request_id_of(m) == rid]
        self.graph.update_state(config, {"messages": remove}, as_node="log_turn")


def workflow_from_settings(settings: Settings, *, llm=None, mcp=None, summaries=None) -> Workflow:
    """The production wiring: real chat model, MCP over HTTP, the context store and the env's checkpointer.
    ``summaries`` is the services' ``SummaryService`` (end-of-session from chat)."""
    from nl2sql_api.db.checkpointer import get_checkpointer
    from nl2sql_api.db.context_engine import session_factory
    from nl2sql_api.graph.mcp_gateway import gateway_from_settings
    from nl2sql_api.graph.results import ResultStore
    from nl2sql_api.graph.store import TurnStore
    from nl2sql_api.graph.tokens import TokenCounter
    from nl2sql_api.prompts.runner import runner_from_settings

    deps = Deps(settings=settings, llm=llm or runner_from_settings(settings), mcp=mcp or gateway_from_settings(settings),
                store=TurnStore(session_factory(settings)), results=ResultStore(settings.resolve(settings.RESULTS_DIR)),
                counter=TokenCounter(settings.LLM_CHAT_MODEL), summaries=summaries)
    return Workflow(deps, get_checkpointer(settings))
