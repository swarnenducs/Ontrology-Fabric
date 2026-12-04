"""E2E conversation tests (validation_plan.md CM-14..16, CM-19, SUM-02).

Uses the stub LLM + fake MCP so the default ``gate_pr`` suite stays offline. Real-LLM variants of
the golden eval live under ``system_tests/`` / ``python -m eval``.
"""
from __future__ import annotations

import pytest
from langchain_core.messages import AIMessage, HumanMessage

from nl2sql_api.db import checkpointer as cp
from nl2sql_api.db import context_engine as ce
from nl2sql_api.db.session_models import ContextSnapshot, SessionSummary
from nl2sql_api.graph.workflow import Workflow
from tests.support.fake_mcp import report_file
from tests.support.workflow_kit import NEEDS_CLARIFICATION, Q1, SESSION, USER, Kit, make_kit

import tiktoken

pytestmark = [pytest.mark.env_local, pytest.mark.gate_pr]

ENC = tiktoken.get_encoding("o200k_base")


def tokens(s: str) -> int:
    return len(ENC.encode(s))


def pad(n: int, word: str = "price") -> str:
    out = " ".join([word] * n)
    assert tokens(out) == n
    return out


@pytest.fixture
def make(local_settings):
    def build(**overrides) -> Kit:
        return make_kit(local_settings.model_copy(update=overrides))
    yield build
    cp.close_checkpointers()
    ce.dispose_engines()


def seed_history(kit: Kit, sizes: list[tuple[int, int]]) -> list[str]:
    msgs, ids = [], []
    for i, (q, a) in enumerate(sizes):
        rid = f"seed{i}"
        ids.append(rid)
        msgs += [
            HumanMessage(pad(q), id=f"{rid}:q", additional_kwargs={"request_id": rid}),
            AIMessage(pad(a, "rows"), id=f"{rid}:a", additional_kwargs={"request_id": rid}),
        ]
    kit.workflow.graph.update_state(Workflow.config(SESSION, USER), {"messages": msgs}, as_node="log_turn")
    return ids


# ---------------------------------------------------------------------- CM-14


def test_cm14_clarification_survives_compaction(make) -> None:
    """Turn clarifies price = agreement price; after compaction a later 'price' question does not re-ask."""
    kit = make(CONTEXT_MAX_TOKENS=2000, CONTEXT_COMPACT_AT=0.75, CONTEXT_KEEP_TURNS=2)
    kit.llm.script("GROUNDING_PROMPT", NEEDS_CLARIFICATION)
    first = kit.ask("What's the price of SKU 12345?")
    assert first.status == "needs_input"
    done = kit.answer("agreement price")
    assert done.status == "answered"
    assert {"term": "price", "meaning": "agreement price"} in kit.state()["clarifications"]

    # Grow history past the compaction threshold, keeping the clarification in state.
    seed_history(kit, [(200, 300)] * 5)
    kit.llm.script("ANSWER_SYNTHESIS_PROMPT", *[{"answer": pad(80, "margin")}] * 2)
    kit.ask("And the rebate on that agreement?")
    assert kit.state()["compaction_count"] >= 1
    assert {"term": "price", "meaning": "agreement price"} in kit.state()["clarifications"]

    # Next ambiguous 'price' question: grounding sees clarifications_given and must not re-ask.
    def grounded_from_clarification(name, payload):
        assert name == "GROUNDING_PROMPT"
        assert any(c.get("meaning") == "agreement price" for c in payload.get("clarifications_given") or [])
        return {"status": "ok", "strategy": "base_tables", "objects": ["dbo.fact_agreement_item"],
                "metrics": ["agreement_product_price_per_ea"],
                "business_terms": [{"term": "price", "mapped_to": "agreement price (ZBPR)", "confidence": 0.95}]}

    kit.llm.script("GROUNDING_PROMPT", grounded_from_clarification)
    kit.llm.script("SQL_GENERATION_PROMPT", {
        "sql": ("SELECT TOP (500) i.AGREEMENT_PROD_NUM, i.AGREEMENT_DERIVED_EA_AMOUNT "
                "FROM dbo.fact_agreement_item AS i WHERE i.CONDITION_TYPE = 'ZBPR'"),
        "objects_used": ["dbo.fact_agreement_item"],
        "metrics_used": ["agreement_product_price_per_ea"],
    })
    later = kit.ask("What's the price of SKU 99999?")
    assert later.status == "answered"
    assert later.trace and "AGREEMENT_DERIVED_EA_AMOUNT" in str(later.trace.get("formulas") or later.trace)
    assert kit.workflow.pending(SESSION, USER) is None


# ---------------------------------------------------------------------- CM-15


def test_cm15_follow_up_survives_compaction(make) -> None:
    """After compaction, 'same for the last quarter' keeps the grouping and uses a 3-month window."""
    kit = make(CONTEXT_MAX_TOKENS=800, CONTEXT_COMPACT_AT=0.75, CONTEXT_KEEP_TURNS=1)
    twelve = ("WITH anchor AS (SELECT MAX(c0.CLAIM_PRICING_DT) AS max_dt FROM dbo.fact_claims AS c0) "
              "SELECT c.CLAIM_FINALISED_AGREEMENT, SUM(c.CLAIM_SUB_TOTAL_2) AS revenue "
              "FROM dbo.fact_claims AS c CROSS JOIN anchor AS a "
              "WHERE c.CLAIM_PRICING_DT > DATEADD(MONTH, -12, a.max_dt) "
              "GROUP BY c.CLAIM_FINALISED_AGREEMENT")
    kit.llm.script("SQL_GENERATION_PROMPT", {
        "sql": twelve, "objects_used": ["dbo.fact_claims"], "metrics_used": ["last_12_months_revenue"],
    })
    kit.llm.script("ANSWER_SYNTHESIS_PROMPT", {"answer": pad(200, "sales")})
    first = kit.ask("What was revenue in the last 12 months by agreement?")
    assert first.status == "answered"

    kit.llm.script("ANSWER_SYNTHESIS_PROMPT", *[{"answer": pad(200, "sales")}] * 3)
    for i in range(3):
        kit.ask(f"filler question {i}")
    assert kit.state()["compaction_count"] >= 1

    generated: dict[str, str] = {}

    def quarter_sql(name, payload):
        assert "quarter" in payload["question"].lower()
        sql = ("WITH anchor AS (SELECT MAX(c0.CLAIM_PRICING_DT) AS max_dt FROM dbo.fact_claims AS c0) "
               "SELECT c.CLAIM_FINALISED_AGREEMENT, SUM(c.CLAIM_SUB_TOTAL_2) AS revenue "
               "FROM dbo.fact_claims AS c CROSS JOIN anchor AS a "
               "WHERE c.CLAIM_PRICING_DT > DATEADD(MONTH, -3, a.max_dt) "
               "GROUP BY c.CLAIM_FINALISED_AGREEMENT")
        generated["sql"] = sql
        return {"sql": sql, "objects_used": ["dbo.fact_claims"], "metrics_used": ["last_12_months_revenue"]}

    kit.llm.script("SQL_GENERATION_PROMPT", quarter_sql)
    kit.llm.script("ANSWER_SYNTHESIS_PROMPT", {"answer": "Quarter revenue by agreement."})
    follow = kit.ask("same for the last quarter")
    assert follow.status == "answered"
    # Fake MCP echoes a fixed sql on execute; assert what the model was asked to generate.
    assert "GROUP BY c.CLAIM_FINALISED_AGREEMENT" in generated["sql"]
    assert "DATEADD(MONTH,-3," in generated["sql"].replace(" ", "")
    assert any("quarter" in c.payload["question"].lower() for c in kit.llm.calls_for("SQL_GENERATION_PROMPT"))


# ---------------------------------------------------------------------- CM-16


def test_cm16_export_after_compaction_keeps_definitions_page(make) -> None:
    kit = make(CONTEXT_MAX_TOKENS=600, CONTEXT_KEEP_TURNS=1)
    kit.llm.script("ANSWER_SYNTHESIS_PROMPT", *[{"answer": pad(180, "price")}] * 4)
    first = kit.ask(Q1)
    for i in range(3):
        kit.ask(f"Question {i}")
    assert kit.state()["compaction_count"] >= 1
    assert first.request_id not in {m.additional_kwargs["request_id"] for m in kit.state()["messages"]}

    def plan(name, payload):
        r = payload["results"][0]
        assert r["request_id"] == first.request_id
        return {"title": "Agreement prices", "sections": [
            {"heading": "Prices", "kind": "table", "request_id": r["request_id"]}],
            "definitions_and_method": [{
                "request_id": r["request_id"], "question": r["question"],
                "objects": r["trace"]["objects"], "formulas": r["trace"]["formulas"],
                "filters": r["trace"]["filters"], "as_of": r["trace"]["as_of"],
                "data_mode": r["trace"]["data_mode"]}]}

    kit.llm.script("DOCUMENT_PLANNER_PROMPT", plan)
    kit.mcp.script("generate_pdf_report", report_file("pdf", {"title": "Agreement prices"}))
    out = kit.ask("Export the results of my first question to PDF")
    assert out.status == "exported"
    (call,) = kit.mcp.calls_to("generate_pdf_report")
    assert call["results"][0]["request_id"] == first.request_id
    assert call["spec"]["definitions_and_method"][0]["request_id"] == first.request_id
    assert "Definitions" in str(call["spec"]) or call["spec"]["definitions_and_method"]


# ---------------------------------------------------------------------- CM-19


def test_cm19_repeated_compaction_keeps_early_facts(make) -> None:
    kit = make(CONTEXT_MAX_TOKENS=500, CONTEXT_COMPACT_AT=0.75, CONTEXT_KEEP_TURNS=1)
    kit.llm.script("GROUNDING_PROMPT", NEEDS_CLARIFICATION)
    assert kit.ask("What's the price of SKU 12345?").status == "needs_input"
    assert kit.answer("agreement price").status == "answered"

    # Compaction prompt must retain objects + clarification from earlier turns.
    def compact(name, payload):
        text = " ".join(t.get("content", "") for t in payload.get("turns") or [])
        prev = payload.get("previous_summary") or ""
        retained = "dbo.fact_agreement_item; price=agreement price; " + prev + text
        return {"running_summary": retained[:400], "questions": [], "objects_used": ["dbo.fact_agreement_item"],
                "filters": [], "clarifications": [{"term": "price", "meaning": "agreement price"}],
                "key_numbers": [], "files": [], "open_threads": []}

    kit.llm.script("CONTEXT_COMPACTION_PROMPT", *[compact] * 10)
    kit.llm.script("ANSWER_SYNTHESIS_PROMPT", *[{"answer": pad(120, "margin")}] * 12)
    for i in range(10):
        kit.ask(f"Question {i} about margins")
    assert kit.state()["compaction_count"] >= 3
    summary = kit.state()["running_summary"]
    assert "fact_agreement_item" in summary and "agreement price" in summary
    assert {"term": "price", "meaning": "agreement price"} in kit.state()["clarifications"]


# ---------------------------------------------------------------------- SUM-02


def test_sum02_end_session_via_chat_intent(make) -> None:
    kit = make()
    kit.ask(Q1)
    out = kit.ask("End session")
    assert out.status == "summarized" and out.answer
    (row,) = kit.rows(SessionSummary)
    assert row.status == "done" and row.trigger == "end"
