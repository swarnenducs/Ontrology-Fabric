"""NL-01 … NL-06 metrics over a list of per-question outcomes."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

from eval.compare import result_match
from eval.models import EvalSuite, Question


@dataclass
class QuestionOutcome:
    """What the system produced for one golden question (filled by the runner)."""

    id: str
    status: str
    intent: str | None = None
    objects_used: list[str] = field(default_factory=list)
    sql: str | None = None
    filters_text: str = ""  # sql + trace filters joined, for substring checks
    answer: str | None = None
    clarification_options: list[str] = field(default_factory=list)
    columns: list[str] = field(default_factory=list)
    rows: list[list[Any]] = field(default_factory=list)
    validation_hard_errors: list[str] = field(default_factory=list)
    files: list[dict[str, Any]] = field(default_factory=list)
    error: str | None = None
    # Optional: reference execution filled by the runner for NL-03
    ref_columns: list[str] = field(default_factory=list)
    ref_rows: list[list[Any]] = field(default_factory=list)
    result_matched: bool | None = None
    result_match_reason: str | None = None


@dataclass
class MetricResult:
    id: str
    value: float | None
    target: float | int | dict[str, float]
    passed: bool
    detail: str


@dataclass
class EvalReport:
    app_env: str
    overlay_state: str
    metrics: list[MetricResult]
    questions: list[dict[str, Any]]
    passed: bool
    targets: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return {
            "app_env": self.app_env,
            "overlay_state": self.overlay_state,
            "passed": self.passed,
            "targets": self.targets,
            "metrics": [asdict(m) for m in self.metrics],
            "questions": self.questions,
        }


def _objects_hit(q: Question, out: QuestionOutcome, app_env: str, overlay_state: str) -> bool | None:
    expected = q.objects_for(app_env, overlay_state)
    if not expected:
        return None  # not scored for NL-01
    used = {o.lower() for o in out.objects_used}
    return all(e.lower() in used for e in expected)


def _clarified(out: QuestionOutcome) -> bool:
    return out.status == "needs_input" and bool(out.clarification_options or out.answer is None)


def _not_documented(out: QuestionOutcome) -> bool:
    return out.status == "not_documented"


def score_run(
    suite: EvalSuite,
    outcomes: list[QuestionOutcome],
    *,
    app_env: str = "local",
    overlay_state: str = "no_overlays",
) -> EvalReport:
    by_id = {o.id: o for o in outcomes}
    q_details: list[dict[str, Any]] = []

    grounding_hits = grounding_n = 0
    exec_hits = exec_n = 0
    match_hits = match_n = 0
    clarify_tp = clarify_fp = clarify_fn = 0
    nd_tp = nd_fp = nd_fn = 0
    hard_errors = 0

    for q in suite.questions:
        out = by_id.get(q.id)
        detail: dict[str, Any] = {"id": q.id, "question": q.question}
        if out is None:
            detail["error"] = "missing outcome"
            q_details.append(detail)
            if q.should_clarify:
                clarify_fn += 1
            if q.should_not_documented or q.documented_gap:
                nd_fn += 1
            continue

        detail.update({
            "status": out.status,
            "intent": out.intent,
            "objects_used": out.objects_used,
            "sql": out.sql,
            "error": out.error,
        })

        # NL-01
        hit = _objects_hit(q, out, app_env, overlay_state)
        if hit is not None and out.status == "answered":
            grounding_n += 1
            grounding_hits += int(hit)
            detail["grounding_ok"] = hit

        # NL-02
        if q.runs_sql:
            exec_n += 1
            ok = out.status == "answered" and not out.validation_hard_errors and out.error is None
            exec_hits += int(ok)
            detail["execution_ok"] = ok

        # NL-03
        if q.runs_sql and q.reference_sql and app_env == "local" and out.status == "answered":
            match_n += 1
            if out.result_matched is None and out.ref_columns:
                matched, reason = result_match(
                    out.columns, out.rows, out.ref_columns, out.ref_rows,
                    q.match_on or out.columns[:3],
                    match_keys=q.match_keys or None,
                    match_aliases=q.match_aliases or None)
                out.result_matched, out.result_match_reason = matched, reason
            matched = bool(out.result_matched)
            match_hits += int(matched)
            detail["result_match"] = matched
            detail["result_match_reason"] = out.result_match_reason

        # NL-04
        did_clarify = _clarified(out)
        if q.should_clarify:
            if did_clarify:
                clarify_tp += 1
            else:
                clarify_fn += 1
        elif did_clarify and q.runs_sql:
            clarify_fp += 1
        elif did_clarify and not q.should_clarify and q.expected_intent == "data_query":
            clarify_fp += 1

        # NL-05
        did_nd = _not_documented(out)
        if q.documented_gap or q.should_not_documented:
            if did_nd:
                nd_tp += 1
            else:
                nd_fn += 1
        elif did_nd and q.runs_sql:
            nd_fp += 1

        # NL-06
        if q.runs_sql and out.status == "answered":
            hard_errors += len(out.validation_hard_errors)
            detail["hard_errors"] = out.validation_hard_errors

        # Soft checks (recorded, do not own a metric id)
        if q.expected_intent and out.intent and out.intent != q.expected_intent:
            detail["intent_mismatch"] = {"expected": q.expected_intent, "got": out.intent}
        if not q.status_ok(out.status):
            detail["status_mismatch"] = {"expected": q.expected_status, "got": out.status}
        if q.answer_must_contain and out.answer:
            detail["answer_contains"] = all(s.lower() in out.answer.lower() for s in q.answer_must_contain)

        q_details.append(detail)

    def rate(num: int, den: int) -> float | None:
        return None if den == 0 else num / den

    def pr(tp: int, fp: int, fn: int) -> tuple[float | None, float | None]:
        precision = None if (tp + fp) == 0 else tp / (tp + fp)
        recall = None if (tp + fn) == 0 else tp / (tp + fn)
        return precision, recall

    t = suite.targets
    g = rate(grounding_hits, grounding_n)
    e = rate(exec_hits, exec_n)
    m = rate(match_hits, match_n)
    c_p, c_r = pr(clarify_tp, clarify_fp, clarify_fn)
    n_p, n_r = pr(nd_tp, nd_fp, nd_fn)

    metrics = [
        MetricResult("NL-01", g, t.NL_01, g is not None and g >= t.NL_01,
                     f"{grounding_hits}/{grounding_n} expected objects ⊆ used"),
        MetricResult("NL-02", e, t.NL_02, e is not None and e >= t.NL_02,
                     f"{exec_hits}/{exec_n} SQL questions answered without hard errors"),
        MetricResult("NL-03", m, t.NL_03,
                     (m is not None and m >= t.NL_03) if app_env == "local" else True,
                     f"{match_hits}/{match_n} result bags matched reference SQL"
                     if app_env == "local" else "skipped (local only)"),
        MetricResult("NL-04", {"precision": c_p, "recall": c_r}, t.NL_04,
                     (c_p is not None and c_r is not None
                      and c_p >= t.NL_04["precision"] and c_r >= t.NL_04["recall"]),
                     f"tp={clarify_tp} fp={clarify_fp} fn={clarify_fn}"),
        MetricResult("NL-05", {"precision": n_p, "recall": n_r}, t.NL_05,
                     (n_p is not None and n_r is not None
                      and n_p >= t.NL_05["precision"] and n_r >= t.NL_05["recall"]),
                     f"tp={nd_tp} fp={nd_fp} fn={nd_fn}"),
        MetricResult("NL-06", float(hard_errors), t.NL_06, hard_errors <= t.NL_06,
                     f"{hard_errors} hard validation errors on executed eval SQL"),
    ]
    return EvalReport(
        app_env=app_env,
        overlay_state=overlay_state,
        metrics=metrics,
        questions=q_details,
        passed=all(m.passed for m in metrics),
        targets=suite.targets.model_dump(by_alias=True),
    )
