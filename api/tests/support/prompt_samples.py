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
                "db_error": None, "attempt": 2, "max_attempts": 3}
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
    "CONTEXT_COMPACTION_PROMPT": {"running_summary": "Asked for agreement prices.", "questions": [Q1],
                                  "objects_used": ["dbo.fact_agreement_item"], "filters": [], "files": [],
                                  "clarifications": [{"term": "price", "meaning": "agreement price"}],
                                  "key_numbers": [{"label": "avg price", "value": "9.88", "as_of": "2026-10-19"}],
                                  "open_threads": []},
}
