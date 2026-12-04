"""Run golden questions through a LangGraph ``Workflow`` (and optional MCP SQL for reference)."""
from __future__ import annotations

import time
import uuid
from dataclasses import dataclass
from typing import Any, Callable, Protocol

from eval.compare import result_match
from eval.models import EvalSuite, Question, load_suite
from eval.scoring import EvalReport, QuestionOutcome, score_run


class WorkflowLike(Protocol):
    def run_turn(self, session_id: str, user_id: str, question: str, **kw: Any) -> Any: ...
    def resume(self, session_id: str, user_id: str, reply: str) -> Any: ...
    def pending(self, session_id: str, user_id: str) -> dict[str, Any] | None: ...


SqlExecutor = Callable[[str], dict[str, Any]]  # returns {columns, rows, ...} or raises


@dataclass
class RunConfig:
    app_env: str = "local"
    overlay_state: str = "no_overlays"
    user_id: str = "eval-user"
    # When set, reference SQL is executed for NL-03 (local only).
    execute_sql: SqlExecutor | None = None
    pause_s: float = 1.5  # pause between questions to ease provider rate limits
    rate_limit_retries: int = 4


def _session() -> str:
    return f"eval-{uuid.uuid4().hex[:12]}"


def _outcome_from_turn(qid: str, turn: Any, *, intent: str | None = None) -> QuestionOutcome:
    status = getattr(turn, "status", None) or (turn.get("status") if isinstance(turn, dict) else None) or "failed"
    answer = getattr(turn, "answer", None) if not isinstance(turn, dict) else turn.get("answer")
    trace = getattr(turn, "trace", None) if not isinstance(turn, dict) else turn.get("trace")
    files = getattr(turn, "files", None) if not isinstance(turn, dict) else turn.get("files")
    question = getattr(turn, "question", None) if not isinstance(turn, dict) else turn.get("question")
    objects: list[str] = []
    sql = None
    filters_text = ""
    columns: list[str] = []
    rows: list[list[Any]] = []
    if isinstance(trace, dict):
        objects = list(trace.get("objects") or [])
        sql = trace.get("sql")
        filters_text = " | ".join(str(x) for x in (trace.get("filters") or [])) + " " + (sql or "")
    options: list[str] = []
    if isinstance(question, dict):
        options = list(question.get("options") or [])
    return QuestionOutcome(
        id=qid,
        status=status,
        intent=intent,
        objects_used=objects,
        sql=sql,
        filters_text=filters_text,
        answer=answer,
        clarification_options=options,
        columns=columns,
        rows=rows,
        files=list(files or []),
    )


def _enrich_from_state(workflow: WorkflowLike, session_id: str, user_id: str, out: QuestionOutcome) -> None:
    """Pull columns/rows/intent/hard errors from the checkpoint when available."""
    graph = getattr(workflow, "graph", None)
    if graph is None:
        return
    config = {"configurable": {"thread_id": session_id, "user_id": user_id}}
    try:
        values = graph.get_state(config).values or {}
    except Exception:
        return
    if not out.intent:
        out.intent = values.get("intent")
    result = values.get("result") or {}
    if result.get("columns") and not out.columns:
        out.columns = list(result["columns"])
        out.rows = list(result.get("preview") or [])
        # Prefer full stored rows when the result store is on the workflow deps.
    store = getattr(getattr(workflow, "deps", None), "results", None)
    ref = None
    for tr in values.get("turn_results") or []:
        if tr.get("result_ref"):
            ref = tr["result_ref"]
    if store is not None and ref:
        try:
            payload = store.load(ref)
            out.columns = list(payload.get("columns") or out.columns)
            out.rows = list(payload.get("rows") or out.rows)
            out.sql = out.sql or payload.get("sql")
        except Exception:
            pass
    gen = values.get("generation") or {}
    if gen.get("objects_used") and not out.objects_used:
        out.objects_used = list(gen["objects_used"])
    validation = values.get("validation") or {}
    errors = validation.get("errors") or []
    out.validation_hard_errors = [
        e.get("code") if isinstance(e, dict) else getattr(e, "code", str(e)) for e in errors
    ]
    if values.get("sql") and not out.sql:
        out.sql = values["sql"]
        out.filters_text = (out.filters_text + " " + values["sql"]).strip()


def _looks_rate_limited(out: QuestionOutcome) -> bool:
    blob = f"{out.status} {out.error} {out.answer}".lower()
    return ("rate" in blob and "limit" in blob) or "429" in blob


def run_question(
    workflow: WorkflowLike,
    q: Question,
    cfg: RunConfig,
) -> QuestionOutcome:
    last: QuestionOutcome | None = None
    for attempt in range(cfg.rate_limit_retries + 1):
        sid = _session()
        for setup in q.setup_questions:
            setup_out = workflow.run_turn(sid, cfg.user_id, setup)
            pending = workflow.pending(sid, cfg.user_id)
            if getattr(setup_out, "status", None) == "needs_input" or pending:
                options = (pending or {}).get("options") or []
                reply = next((o for o in options if "agreement" in o.lower()),
                             options[0] if options else "agreement price")
                workflow.resume(sid, cfg.user_id, reply)

        turn = workflow.run_turn(sid, cfg.user_id, q.question)
        out = _outcome_from_turn(q.id, turn)
        _enrich_from_state(workflow, sid, cfg.user_id, out)

        if out.status == "needs_input" and q.should_clarify:
            return out

        if out.status == "needs_input" and q.id == "Q9":
            turn = workflow.resume(sid, cfg.user_id,
                                   "NEW_FRANCHISE=Alpha; NEW_COT=Retail; NEW_COMMITMENT=100")
            out = _outcome_from_turn(q.id, turn, intent=out.intent or "procedure_call")
            _enrich_from_state(workflow, sid, cfg.user_id, out)

        if q.runs_sql and q.reference_sql and cfg.app_env == "local" and cfg.execute_sql and out.status == "answered":
            try:
                ref = cfg.execute_sql(q.reference_sql)
                out.ref_columns = list(ref.get("columns") or [])
                out.ref_rows = list(ref.get("rows") or [])
                keys = q.match_on or out.ref_columns[:3]
                matched, reason = result_match(
                    out.columns, out.rows, out.ref_columns, out.ref_rows, keys,
                    match_keys=q.match_keys or None,
                    match_aliases=q.match_aliases or None)
                out.result_matched, out.result_match_reason = matched, reason
            except Exception as exc:  # noqa: BLE001 — surface in the report
                out.result_matched = False
                out.result_match_reason = f"reference SQL failed: {exc}"

        last = out
        if not _looks_rate_limited(out) and out.status != "failed":
            return out
        if attempt < cfg.rate_limit_retries:
            time.sleep(min(60.0, 5.0 * (2 ** attempt)))
    assert last is not None
    return last


def run_suite(
    workflow: WorkflowLike,
    suite: EvalSuite | None = None,
    cfg: RunConfig | None = None,
    *,
    question_ids: list[str] | None = None,
) -> tuple[EvalReport, list[QuestionOutcome]]:
    suite = suite or load_suite()
    cfg = cfg or RunConfig()
    questions = suite.questions if not question_ids else [suite.by_id(i) for i in question_ids]
    outcomes: list[QuestionOutcome] = []
    for i, q in enumerate(questions):
        if i and cfg.pause_s > 0:
            time.sleep(cfg.pause_s)
        outcomes.append(run_question(workflow, q, cfg))
    report = score_run(suite if not question_ids else EvalSuite(
        version=suite.version, targets=suite.targets, questions=questions), outcomes,
        app_env=cfg.app_env, overlay_state=cfg.overlay_state)
    return report, outcomes


def make_api_eval_runner(workflow: WorkflowLike, *, app_env: str = "local",
                        overlay_state: str = "no_overlays",
                        execute_sql: SqlExecutor | None = None,
                        suite_path=None) -> Callable[[], dict[str, Any]]:
    """Callable for ``Services.eval_runner`` / ``POST /admin/eval/run``."""

    def _run() -> dict[str, Any]:
        suite = load_suite(suite_path)
        report, _ = run_suite(workflow, suite, RunConfig(
            app_env=app_env, overlay_state=overlay_state, execute_sql=execute_sql))
        return report.to_dict()

    return _run
