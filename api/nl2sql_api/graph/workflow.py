"""The LangGraph workflow (plan.md §11) and a small runner for the services.

``build_graph(deps)`` wires the nodes; ``Workflow`` compiles it with the environment's checkpointer
(``get_checkpointer``: SqliteSaver locally, MSSQLCheckpointSaver on Azure SQL) and runs one turn per call.
``thread_id`` is the session id, so a clarification or parameter question pauses the graph with
``interrupt()`` and ``resume`` continues the same turn.

Deviations from the diagram (both deliberate): ``describe_object`` has its own branch (answered from the
ontology, golden Q13), and every branch ends in ``log_turn`` so exports and session ends are logged too.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from functools import partial
from typing import Any, Callable

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command

from nl2sql_api.config import Settings
from nl2sql_api.graph import nodes as n
from nl2sql_api.graph.context import history_tokens
from nl2sql_api.graph.nodes import Deps, Nodes
from nl2sql_api.graph.state import GraphState


def build_graph(deps: Deps) -> StateGraph:
    nd = Nodes(deps)
    max_attempts = deps.settings.SQL_MAX_ATTEMPTS
    g = StateGraph(GraphState)
    for name in ("manage_context", "intent_router", "ground_question", "clarify", "plan_strategy", "generate_sql",
                 "validate_sql", "correct_sql", "execute_sql", "format_answer", "collect_params", "execute_procedure",
                 "describe_object", "respond_not_documented", "respond_failure", "plan_document", "call_ppt_mcp",
                 "call_pdf_mcp", "summarize_session", "save_summary", "log_turn"):
        g.add_node(name, getattr(nd, name))

    g.add_edge(START, "manage_context")
    g.add_edge("manage_context", "intent_router")
    g.add_conditional_edges("intent_router", n.route_intent,
                            ["ground_question", "describe_object", "plan_document", "summarize_session", "respond_failure"])
    g.add_conditional_edges("ground_question", n.route_grounding,
                            ["clarify", "respond_not_documented", "collect_params", "plan_strategy", "respond_failure"])
    g.add_conditional_edges("clarify", n.route_clarify, ["ground_question", "collect_params"])
    g.add_edge("plan_strategy", "generate_sql")
    g.add_conditional_edges("generate_sql", n.route_generated, ["validate_sql", "respond_failure"])
    g.add_conditional_edges("validate_sql", partial(n.route_validation, max_attempts=max_attempts),
                            ["execute_sql", "correct_sql", "respond_failure"])
    g.add_conditional_edges("correct_sql", n.route_generated, ["validate_sql", "respond_failure"])
    g.add_conditional_edges("execute_sql", partial(n.route_execution, max_attempts=max_attempts),
                            ["format_answer", "correct_sql", "respond_failure"])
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
    status: str  # answered | not_documented | failed | unavailable | exported | summarized | needs_input
    answer: str | None
    question: dict[str, Any] | None = None  # the pending clarification / parameter question
    trace: dict[str, Any] | None = None
    files: list[dict[str, Any]] = field(default_factory=list)
    context_tokens: int | None = None


class Workflow:
    def __init__(self, deps: Deps, checkpointer: BaseCheckpointSaver) -> None:
        self.deps = deps
        self.graph = build_graph(deps).compile(checkpointer=checkpointer)

    @staticmethod
    def config(session_id: str, user_id: str) -> dict[str, Any]:
        return {"configurable": {"thread_id": session_id, "user_id": user_id}}

    def pending(self, session_id: str, user_id: str) -> dict[str, Any] | None:
        """The question the session is waiting on, if the last turn paused at an interrupt."""
        snap = self.graph.get_state(self.config(session_id, user_id))
        return snap.interrupts[0].value if snap.interrupts else None

    def run_turn(self, session_id: str, user_id: str, question: str, request_id: str | None = None,
                 on_step: Callable[[str], None] | None = None, *, forced_intent: str | None = None,
                 export_formats: list[str] | None = None, export_request_ids: list[str] | None = None) -> TurnOutcome:
        # The forced fields are always written (None by default) so a value never leaks into the next turn.
        payload: dict[str, Any] = {"question": question, "forced_intent": forced_intent,
                                   "forced_formats": export_formats, "export_request_ids": export_request_ids}
        if request_id:
            payload["request_id"] = request_id
        return self._run(payload, session_id, user_id, on_step)

    def resume(self, session_id: str, user_id: str, answer: str,
               on_step: Callable[[str], None] | None = None) -> TurnOutcome:
        return self._run(Command(resume={"answer": answer}), session_id, user_id, on_step)

    def window_tokens(self, state: dict[str, Any]) -> int:
        """What the next turn will carry: the running summary and the messages kept now, this turn included.
        (The state's ``context_tokens`` is measured at the start of a turn, for the compaction decision.)"""
        return history_tokens(self.deps.counter, state.get("running_summary"), state.get("messages", []))

    def _run(self, payload: Any, session_id: str, user_id: str, on_step: Callable[[str], None] | None) -> TurnOutcome:
        """``on_step(node)`` is called after each node (progress for the streaming API)."""
        config = self.config(session_id, user_id)
        for chunk in self.graph.stream(payload, config, stream_mode="updates"):
            if on_step is not None:
                for node in chunk:
                    if node != "__interrupt__":
                        on_step(node)
        snap = self.graph.get_state(config)
        state = snap.values
        if snap.interrupts:
            return TurnOutcome(request_id=state["request_id"], status="needs_input", answer=None,
                               question=snap.interrupts[0].value, context_tokens=self.window_tokens(state))
        files = [f for f in state.get("files", []) if f.get("turn") == state["request_id"]]
        return TurnOutcome(request_id=state["request_id"], status=state.get("status") or "failed",
                           answer=state.get("answer"), trace=state.get("grounding_trace"), files=files,
                           context_tokens=self.window_tokens(state))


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
