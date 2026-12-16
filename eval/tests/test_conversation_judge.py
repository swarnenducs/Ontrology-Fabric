"""The conversation judge (eval/run_conversations.py) on canned turns. No LLM, no MCP."""
from __future__ import annotations

import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))

from eval.run_conversations import check_turn, load_cases, observe  # noqa: E402

MCP_CALLS = [{"kind": "mcp", "name": "resolve_ontology"}, {"kind": "mcp", "name": "execute_readonly_sql"}]


def _list(values):
    return {"blocks": [{"type": "text", "markdown": "x"},
                       {"type": "list", "items": [{"v": v, "d": v} for v in values]}]}


def test_route_from_intent_and_calls():
    assert observe("data_query", MCP_CALLS, "answered", "", None, None).route == "new_query"
    assert observe("result_followup", [], "answered", "", None, None).route == "from_previous"
    assert observe("result_followup", MCP_CALLS, "answered", "", None, None).route == "new_query"  # handed off
    assert observe("draft_email", [], "answered", "", None, None).route == "email"
    assert observe("full_results", [], "answered", "", None, None).route == "excel"


def test_the_repeated_class_of_trade_list_fails():
    """The 2026-12-16 report: 'C2, C4, C4, C4 ...' from SELECT without DISTINCT."""
    seen = observe("data_query", MCP_CALLS, "answered", "five classes", _list(["C2", "C4", "C4", "C4", "C1", "C1"]),
                   {"sql": "SELECT TOP 500 mem.MEM_CLASS_OF_TRADE FROM dbo.dim_membership AS mem"})
    problems = check_turn({"route": "new_query", "sql_has_any": ["DISTINCT", "GROUP BY"], "no_repeats": True}, seen)
    assert any("SQL lacks" in p for p in problems) and any("repeats values" in p for p in problems)


def test_a_distinct_list_passes():
    seen = observe("data_query", MCP_CALLS, "answered", "five classes", _list(["C1", "C2", "C3", "C4", "C5"]),
                   {"sql": "SELECT DISTINCT MEM_CLASS_OF_TRADE FROM dbo.dim_membership"})
    assert check_turn({"route": "new_query", "status": "answered", "sql_has_any": ["DISTINCT", "GROUP BY"],
                       "no_repeats": True}, seen) == []


def test_wording_checks_ignore_the_details_pointer():
    text = "**Key points**\n- 3 products\n\n_Technical details (data sources, rules and SQL) are under **Details** for the data team._"
    seen = observe("explain_previous", [], "answered", text, None, None)
    assert check_turn({"route": "explain", "answer_has": ["key points"], "no_tech_words": True}, seen) == []
    seen = observe("explain_previous", [], "answered", "It uses dbo.fact_agreement_item", None, None)
    assert check_turn({"no_tech_words": True}, seen) == ["technical words: dbo.fact_agreement_item"]


def test_the_case_file_is_well_formed():
    cases = load_cases(REPO / "eval" / "conversation_cases.yml")
    ids = [c["id"] for c in cases]
    assert len(ids) == len(set(ids)) >= 16
    allowed = {"route", "status", "sql_has_any", "no_repeats", "answer_has", "answer_not", "no_tech_words"}
    for c in cases:
        for t in c["turns"]:
            assert t["say"] and set(t.get("expect") or {}) <= allowed, (c["id"], t)
