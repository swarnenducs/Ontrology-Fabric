"""Offline scoring of canned outcomes (NL-01..NL-06). No LLM, no MCP."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))

from eval.compare import result_match
from eval.models import load_suite
from eval.scoring import QuestionOutcome, score_run

pytestmark = [pytest.mark.env_local, pytest.mark.gate_pr]


@pytest.fixture(scope="module")
def suite():
    return load_suite()


def test_suite_has_fifteen_questions(suite) -> None:
    assert [q.id for q in suite.questions] == [f"Q{i}" for i in range(1, 16)]


def test_result_match_bag_equality() -> None:
    ok, _ = result_match(
        ["A", "B"], [[1, 2.0], [3, 4]],
        ["B", "A"], [[4, 3], [2.0000001, 1]],
        ["A", "B"],
    )
    assert ok
    bad, reason = result_match(["A"], [[1]], ["A"], [[2]], ["A"])
    assert not bad and "differ" in reason


def test_result_match_allows_aliased_value_column() -> None:
    ok, reason = result_match(
        ["AGREEMENT_PROD_NUM", "AGREEMENT_PRICE_PER_EA"],
        [["P1", 10.0], ["P2", 20.0]],
        ["AGREEMENT_PROD_NUM", "AGREEMENT_DERIVED_EA_AMOUNT"],
        [["P2", 20.0], ["P1", 10.0]],
        ["AGREEMENT_PROD_NUM", "AGREEMENT_DERIVED_EA_AMOUNT"],
        match_keys=["AGREEMENT_PROD_NUM"],
        match_aliases={"AGREEMENT_DERIVED_EA_AMOUNT": ["AGREEMENT_PRICE_PER_EA"]},
    )
    assert ok, reason


def test_result_match_float_tolerance_on_metrics() -> None:
    ok, reason = result_match(
        ["franchise", "gross_margin_percent"],
        [["Alpha", 50.644991]],
        ["PROD_MAJOR_GRP_DESC", "gross_margin_pct"],
        [["Alpha", 50.641704]],
        ["PROD_MAJOR_GRP_DESC", "gross_margin_pct"],
        match_keys=["PROD_MAJOR_GRP_DESC"],
        match_aliases={"PROD_MAJOR_GRP_DESC": ["franchise"], "gross_margin_pct": ["gross_margin_percent"]},
    )
    assert ok, reason


def _perfect_local(suite) -> list[QuestionOutcome]:
    """Canned outcomes that should meet every local target under no_overlays."""
    outs: list[QuestionOutcome] = []
    for q in suite.questions:
        if q.id == "Q10":
            outs.append(QuestionOutcome(id=q.id, status="needs_input", intent="data_query",
                                        clarification_options=["agreement price", "list price"]))
        elif q.id in ("Q11", "Q12"):
            outs.append(QuestionOutcome(id=q.id, status="not_documented", intent="data_query"))
        elif q.id == "Q9":
            outs.append(QuestionOutcome(id=q.id, status="unavailable", intent="procedure_call"))
        elif q.id == "Q13":
            outs.append(QuestionOutcome(id=q.id, status="answered", intent="describe_object",
                                        answer="ZBGP is Membership on the agreement."))
        elif q.id == "Q14":
            outs.append(QuestionOutcome(id=q.id, status="exported", intent="export_ppt",
                                        files=[{"format": "pptx"}, {"format": "pdf"}]))
        elif q.id == "Q15":
            outs.append(QuestionOutcome(id=q.id, status="summarized", intent="end_session"))
        else:
            objs = q.objects_for("local", "no_overlays")
            rows = [[1, 2.5]]
            cols = q.match_on or ["x", "y"]
            if len(cols) == 1:
                rows = [[1]]
            elif len(cols) == 3:
                rows = [[1, 2, 3.0]]
            out = QuestionOutcome(
                id=q.id, status="answered", intent="data_query", objects_used=objs,
                sql="SELECT 1", columns=cols, rows=rows,
                ref_columns=cols, ref_rows=rows, result_matched=True, result_match_reason="ok",
            )
            outs.append(out)
    return outs


def test_perfect_run_passes_all_targets(suite) -> None:
    report = score_run(suite, _perfect_local(suite), app_env="local", overlay_state="no_overlays")
    assert report.passed, [(m.id, m.value, m.detail) for m in report.metrics if not m.passed]


def test_missed_gap_fails_nl05_recall(suite) -> None:
    outs = _perfect_local(suite)
    for o in outs:
        if o.id == "Q11":
            o.status = "answered"
            o.objects_used = ["dbo.fact_claims"]
    report = score_run(suite, outs, app_env="local", overlay_state="no_overlays")
    nl05 = next(m for m in report.metrics if m.id == "NL-05")
    assert not nl05.passed and nl05.value["recall"] < 1.0


def test_q1_objects_for_no_overlays(suite) -> None:
    q1 = suite.by_id("Q1")
    assert q1.objects_for("local", "no_overlays") == ["dbo.fact_agreement_item"]
    q5 = suite.by_id("Q5")
    assert "dbo.fact_claims" in q5.objects_for("local", "no_overlays")
    assert q5.objects_for("azure", "with_overlays") == ["dbo.vw_discount_behaviour_agent"]
