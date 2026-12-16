"""Workflow state (plan.md §11). Kept in the checkpoint, so it holds references and previews, never full
result rows (those live in the result store).

Session-long fields: ``messages`` (the conversation, compacted by ``manage_context``), ``running_summary``,
``context_tokens``, ``compaction_count``, ``turn_results`` (references for exports, never dropped by
compaction), ``clarifications`` (meanings the user chose, sent to retrieval on every turn) and ``files``.
Every other field belongs to the current turn and is reset when a new turn starts.
"""
from __future__ import annotations

import operator
from typing import Annotated, Any, TypedDict

from langchain_core.messages import AnyMessage
from langgraph.graph.message import add_messages


class TurnResult(TypedDict):
    """What an export needs about an earlier answer (DOCUMENT_PLANNER_PROMPT input + the stored rows)."""

    request_id: str
    question: str
    columns: list[str]
    row_count: int
    truncated: bool
    answer: str
    trace: dict[str, Any]
    result_ref: str


class GraphState(TypedDict, total=False):
    # --- session ---------------------------------------------------------------------
    messages: Annotated[list[AnyMessage], add_messages]
    running_summary: str
    context_tokens: int
    compaction_count: int
    compaction_failed: bool
    turn_results: Annotated[list[TurnResult], operator.add]
    clarifications: Annotated[list[dict[str, str]], operator.add]
    files: Annotated[list[dict[str, Any]], operator.add]

    # --- current turn ----------------------------------------------------------------
    question: str
    request_id: str
    started_at: float
    forced_intent: str | None  # set by the API's export route: skip the intent model
    forced_formats: list[str] | None
    export_request_ids: list[str] | None  # restrict an export to these results
    intent: str | None
    export_formats: list[str]
    turn_context: dict[str, Any] | None  # compact prior turns for follow-up routing (from ChatSessionLog)
    target_ref: str | None  # T-1 … from router / fast path
    target_request_id: str | None
    explain_focus: str | None
    intent_confidence: float | None
    followup_kind: str | None
    rewritten_question: str | None
    target_turn: dict[str, Any] | None
    no_target: bool
    mcp_context: dict[str, Any] | None
    context_yaml: str | None
    grounding: dict[str, Any] | None
    strategy: str | None
    clarify: dict[str, Any] | None  # what to ask: {"kind", "question", "options"}
    clarify_rounds: int
    procedure: dict[str, Any] | None
    params: dict[str, Any]
    generation: dict[str, Any] | None
    sql: str | None
    validation: dict[str, Any] | None
    db_error: str | None
    attempts: int
    issues_seen: list[dict[str, Any]]
    result: dict[str, Any] | None  # summary + preview; full rows in the result store (result_ref)
    review: dict[str, Any] | None  # result review: {answers_question, problem, fix_hint, source, caution}
    review_rounds: int  # corrected queries asked for by the result review this turn
    agent: dict[str, Any] | None  # analyst agent summary: steps, queries, how it ended, the query used
    answer: str | None
    answer_payload: dict[str, Any] | None  # typed blocks envelope (§5.6); Resume re-renders from this
    grounding_trace: dict[str, Any] | None
    not_documented: list[str]
    log_ontology_gap: bool  # force OntologyBacklog even on follow-up extract failures
    status: str | None  # answered | not_documented | failed | unavailable | exported | summarized
    failure: str | None  # a user-safe reason when the turn cannot be answered
    call_log: list[dict[str, Any]]  # underlying LLM/MCP calls this turn (names + timings; no bodies)


TURN_DEFAULTS: dict[str, Any] = {
    "intent": None, "export_formats": [], "turn_context": None, "target_ref": None, "target_request_id": None,
    "explain_focus": None, "intent_confidence": None, "followup_kind": None, "rewritten_question": None,
    "target_turn": None, "no_target": False,
    "mcp_context": None, "context_yaml": None, "grounding": None,
    "strategy": None, "clarify": None, "clarify_rounds": 0, "procedure": None, "params": {}, "generation": None,
    "sql": None, "validation": None, "db_error": None, "attempts": 0, "issues_seen": [], "result": None,
    "review": None, "review_rounds": 0, "agent": None,
    "answer": None, "answer_payload": None, "grounding_trace": None, "not_documented": [],
    "log_ontology_gap": False, "status": None, "failure": None, "call_log": [],
}
