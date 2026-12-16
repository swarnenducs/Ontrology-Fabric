"""Realistic inputs for every registered prompt.

Ontology knowledge comes from fixtures exported by the MCP server (tests/fixtures/mcp/, refreshed with
mcp_server/scripts/export_contract_fixtures.py): the API shares no code with the MCP server.
"""
from __future__ import annotations

import json
from functools import cache
from pathlib import Path
from typing import Any

from nl2sql_api.prompts.models import GroundingTrace

MCP_FIXTURES = Path(__file__).resolve().parent.parent / "fixtures" / "mcp"


@cache
def _fixture(name: str) -> Any:
    return json.loads((MCP_FIXTURES / name).read_text(encoding="utf-8"))


def ontology_terms() -> dict[str, list[str]]:
    """Semantic-rule ids, entity columns, condition codes and schema objects of the ontology."""
    return _fixture("ontology_terms.json")


Q1 = _fixture("grounding_contexts.json")["Q1"]["question"]


def grounding_context_yaml(question: str = Q1) -> str:
    """The MCP server's grounding context for Q1. Other questions reuse it: the prompt tests that pass
    another question only check how the question itself is placed in the prompt."""
    return _fixture("grounding_contexts.json")["Q1"]["context_yaml"]


def trace() -> dict[str, Any]:
    return GroundingTrace(
        objects=["dbo.fact_agreement_item"], metrics=["agreement_product_price_per_ea"],
        formulas=["fact_agreement_item.AGREEMENT_DERIVED_EA_AMOUNT"],
        filters=["CONDITION_TYPE = 'ZBPR'", "ISNULL(AGREEMENT_DEL_IND, '') <> 'X'"],
        as_of="2026-10-19", row_count=3, data_mode="local_mirror",
        sql="SELECT TOP (500) i.AGREEMENT_PROD_NUM FROM dbo.fact_agreement_item AS i",
    ).model_dump(mode="json")


def payload(name: str, question: str = Q1) -> dict[str, Any]:
    convo = {"running_summary": "User asked about agreement prices; price = agreement price (clarified).",
             "recent_turns": [{"role": "user", "content": "Show agreement 0000012345"},
                              {"role": "assistant", "content": "Agreement 0000012345 has 3 products."}]}
    if name == "INTENT_ROUTER_PROMPT":
        return {"question": question, "has_results": True, "turn_context": {"turns": []}, **convo}
    if name == "GROUNDING_PROMPT":
        return {"question": question, "context_yaml": grounding_context_yaml(question), "data_mode": "local_mirror",
                "clarifications_given": [{"term": "price", "meaning": "agreement price"}], **convo}
    if name == "SQL_GENERATION_PROMPT":
        return {"question": question, "context_yaml": grounding_context_yaml(question), "row_cap": 500,
                "grounding": {"status": "ok", "strategy": "base_tables", "objects": ["dbo.fact_agreement_item"],
                              "metrics": ["agreement_product_price_per_ea"], "rules_applied": ["AGREEMENT_PRICE"]},
                **convo}
    if name == "SQL_CORRECTION_PROMPT":
        return {"question": question, "context_yaml": grounding_context_yaml(question), "row_cap": 500,
                "failed_sql": "SELECT AGREEMENT_PROD_NUM FROM fact_agreement_item",
                "validation_issues": [{"severity": "error", "code": "UNQUALIFIED_OBJECT",
                                       "message": "object fact_agreement_item has no schema"}],
                "db_error": None, "result_problem": None, "attempt": 2, "max_attempts": 3}
    if name == "PROCEDURE_PARAM_PROMPT":
        return {"question": "Is this deal margin accretive for agreement 0000012345?",
                "procedure": "dbo.usp_CPQ_Prompt_MarginAccretive", "purpose": "Margin accretion check for a deal.",
                "parameters": [{"name": "AGREEMENT_NUM", "type": "varchar(10)"},
                               {"name": "NEW_COMMITMENT", "type": "decimal(18,2)"}], **convo}
    if name == "ANSWER_SYNTHESIS_PROMPT":
        return {"question": question, "trace": trace(), "columns": ["AGREEMENT_PROD_NUM", "AGREEMENT_DERIVED_EA_AMOUNT"],
                "rows_preview": [["000000000000012345", 12.5], ["000000000000012346", 7.25]],
                "row_count": 2, "truncated": False, "aggregates": {"avg_price": 9.875}}
    if name == "DOCUMENT_PLANNER_PROMPT":
        return {"request": "Export these results to PowerPoint", "format": "pptx",
                "results": [{"request_id": "r-1", "question": question,
                             "columns": ["AGREEMENT_PROD_NUM", "AGREEMENT_DERIVED_EA_AMOUNT"], "row_count": 2,
                             "answer": "Two products; average agreement price 9.88 per each.", "trace": trace()}]}
    if name == "SESSION_SUMMARY_PROMPT":
        return {"earlier_summary": "User clarified price = agreement price.",
                "turns": [{"request_id": "r-1", "question": question, "status": "ok",
                           "objects_used": ["dbo.fact_agreement_item"], "metrics_used": ["agreement_product_price_per_ea"],
                           "answer": "Two products; average agreement price 9.88 per each."},
                          {"request_id": "r-2", "question": "Show churn rate by sales rep", "status": "not_documented",
                           "objects_used": [], "metrics_used": [], "answer": "NOT_DOCUMENTED: churn rate is not documented."}],
                "files": ["report_r-1.pptx"]}
    if name in ("EXPLAIN_TURN_PROMPT", "DRAFT_EMAIL_PROMPT"):
        base = {"request": "explain that in simple terms" if name == "EXPLAIN_TURN_PROMPT"
                else "draft an email to the sales team about this",
                "question": question, "answer": "Two products are priced on agreement 0000012345.",
                "facts": ["Business data used: agreement item.", "Figures are as of 2026-10-19.",
                          "The figures come from the local test copy of the data (synthetic), not live figures."],
                "columns": ["Agreement Prod Num", "Agreement Derived Ea Amount"],
                "rows_preview": [["000000000000012345", 12.5], ["000000000000012346", 7.25]], "row_count": 2}
        return {**base, "focus": "all"} if name == "EXPLAIN_TURN_PROMPT" else base
    if name == "ANALYST_AGENT_PROMPT":
        return {"question": "can you give me the common products these five agreements have",
                "context_yaml": grounding_context_yaml(question),
                "grounding": {"status": "ok", "objects": ["dbo.fact_agreement_item"], "metrics": []},
                "earlier_results": [{"ref": "T-1", "request_id": "r-1", "question": "top 5 agreements by revenue",
                                     "row_count": 5, "columns": ["agreement_number", "total_revenue"],
                                     "key_values": {"agreement_number": ["0000012345", "0000012368"]}}],
                "clarifications": [{"term": "price", "meaning": "agreement price"}], "step_budget": 8,
                "row_cap": 500, "data_mode": "local_mirror", **convo}
    if name == "RESULT_REVIEW_PROMPT":
        return {"question": "what classes of trade are there", "row_count": 50, "truncated": False,
                "sql": "SELECT TOP 500 m.MEM_CLASS_OF_TRADE FROM dbo.dim_membership AS m",
                "columns": ["MEM_CLASS_OF_TRADE"], "rows_preview": [["C2"], ["C4"], ["C4"], ["C1"]]}
    if name == "CONTEXT_COMPACTION_PROMPT":
        return {"previous_summary": "User clarified price = agreement price.", "target_tokens": 800,
                "turns": [{"role": "user", "content": question},
                          {"role": "assistant", "content": "Two products; average agreement price 9.88 per each (as of 2026-10-19)."}]}
    raise KeyError(name)


VALID_OUTPUTS: dict[str, dict[str, Any]] = {
    "INTENT_ROUTER_PROMPT": {"intent": "data_query", "reason": "asks for prices"},
    "GROUNDING_PROMPT": {"status": "ok", "strategy": "base_tables", "objects": ["dbo.fact_agreement_item"],
                         "metrics": ["agreement_product_price_per_ea"], "rules_applied": ["AGREEMENT_PRICE"],
                         "business_terms": [{"term": "price", "mapped_to": "agreement price (ZBPR)", "confidence": 0.9}]},
    "SQL_GENERATION_PROMPT": {"sql": "SELECT TOP (500) i.AGREEMENT_PROD_NUM FROM dbo.fact_agreement_item AS i",
                              "objects_used": ["dbo.fact_agreement_item"]},
    "SQL_CORRECTION_PROMPT": {"sql": "SELECT TOP (500) i.AGREEMENT_PROD_NUM FROM dbo.fact_agreement_item AS i",
                              "changes": ["added dbo schema"]},
    "PROCEDURE_PARAM_PROMPT": {"procedure": "dbo.usp_CPQ_Prompt_MarginAccretive",
                               "parameters": [{"name": "AGREEMENT_NUM", "value": "0000012345"}],
                               "missing": ["NEW_COMMITMENT"], "clarifying_question": "What is the new commitment?"},
    "ANSWER_SYNTHESIS_PROMPT": {"answer": "Two products are priced on agreement 0000012345.", "highlights": ["12.50 per each"]},
    "DOCUMENT_PLANNER_PROMPT": {"title": "Agreement prices", "sections": [
        {"heading": "Prices", "kind": "table", "request_id": "r-1"},
        {"heading": "Trend", "kind": "chart", "request_id": "r-1", "chart": {"type": "bar", "x": "AGREEMENT_PROD_NUM",
                                                                              "y": ["AGREEMENT_DERIVED_EA_AMOUNT"]}}],
        "definitions_and_method": [{"request_id": "r-1", "question": Q1, "objects": ["dbo.fact_agreement_item"]}]},
    "SESSION_SUMMARY_PROMPT": {"summary_text": "The user reviewed agreement prices.", "questions": [Q1],
                               "objects_used": ["dbo.fact_agreement_item"], "metrics": [], "key_findings": [],
                               "files": [], "not_documented_requests": [{"request": "churn rate", "reason": "not documented"}],
                               "clarifications": [{"term": "price", "meaning": "agreement price"}]},
    "EXPLAIN_TURN_PROMPT": {"headline": "Two products carry an agreement price.",
                            "key_points": ["The higher price is 12.50 per each.", "Figures are as of 2026-10-19."],
                            "how_it_was_worked_out": ["I used the agreement prices on file."],
                            "keep_in_mind": ["These figures come from test data."], "next_questions": []},
    "DRAFT_EMAIL_PROMPT": {"subject": "Agreement 0000012345 prices", "recipient": "sales team",
                           "greeting": "Hi team,", "body": ["Two products are priced on agreement 0000012345."],
                           "key_figures": ["12.50 per each"], "closing": "Happy to walk through the details."},
    "ANALYST_AGENT_PROMPT": {"status": "answered", "query_id": "Q2",
                             "summary": "No product is on all five agreements; two are on three of them.",
                             "fallback_note": "Showing the products shared by the most of the five."},
    "RESULT_REVIEW_PROMPT": {"answers_question": False,
                             "problem": "The result repeats class codes once per membership row.",
                             "fix_hint": "Select the distinct class codes."},
    "CONTEXT_COMPACTION_PROMPT": {"running_summary": "Asked for agreement prices.", "questions": [Q1],
                                  "objects_used": ["dbo.fact_agreement_item"], "filters": [], "files": [],
                                  "clarifications": [{"term": "price", "meaning": "agreement price"}],
                                  "key_numbers": [{"label": "avg price", "value": "9.88", "as_of": "2026-10-19"}],
                                  "open_threads": []},
}
