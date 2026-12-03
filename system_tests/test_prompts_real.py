"""Prompts against the real chat model (marker real_llm; needs LLM_* in api/.env). Excluded from the default run:
    (in system_tests/) ../.venv/Scripts/python -m pytest -m real_llm test_prompts_real.py

Checks that the prompts work end to end with the configured model: routing, grounding (ok / clarify /
NOT_DOCUMENTED), and generated SQL that passes the validator and runs on the local mirror.
"""
from __future__ import annotations

import pytest

from conftest import API_ROOT
from fabric_mcp.config import Settings as McpSettings
from fabric_mcp.ontology.loader import Ontology
from fabric_mcp.ontology.retriever import Retriever
from fabric_mcp.sql.executor import execute_readonly
from fabric_mcp.sql.validator import validate_sql
from nl2sql_api.config import Settings as ApiSettings
from nl2sql_api.llm.factory import LLMConfigError
from nl2sql_api.prompts.models import GroundingResult, IntentResult, SqlGeneration
from nl2sql_api.prompts.runner import PromptRunner, runner_from_settings

pytestmark = [pytest.mark.env_local, pytest.mark.real_llm, pytest.mark.gate_rel]

NO_CONVO = {"running_summary": "", "recent_turns": []}


@pytest.fixture(scope="module")
def runner() -> PromptRunner:
    settings = ApiSettings(_env_file=API_ROOT / ".env")
    try:
        return runner_from_settings(settings)
    except LLMConfigError as exc:
        pytest.skip(f"no chat model configured in .env: {exc}")


@pytest.fixture(scope="module")
def retriever(ontology: Ontology) -> Retriever:
    return Retriever(ontology)


def ground(runner: PromptRunner, retriever: Retriever, question: str, clarifications=()) -> GroundingResult:
    ctx = retriever.retrieve(question, clarifications)
    return runner.invoke("GROUNDING_PROMPT", {"question": question, "context_yaml": ctx.to_prompt_yaml(),
                                              "data_mode": "local_mirror", "clarifications_given": list(clarifications),
                                              **NO_CONVO})


@pytest.mark.parametrize("question, intent", [
    ("What is the agreement price for each product on agreement 0000012345?", "data_query"),
    ("Is this deal margin accretive?", "procedure_call"),
    ("What does ZBGP mean?", "describe_object"),
    ("Export these results to PowerPoint and PDF", "export_ppt"),
    ("End session", "end_session"),
])
def test_intent_router(runner: PromptRunner, question: str, intent: str) -> None:
    out = runner.invoke("INTENT_ROUTER_PROMPT", {"question": question, "has_results": True, **NO_CONVO})
    assert isinstance(out, IntentResult) and out.intent == intent, out
    if intent == "export_ppt":
        assert set(out.export_formats) == {"pptx", "pdf"}


def test_grounding_ok(runner: PromptRunner, retriever: Retriever) -> None:
    out = ground(runner, retriever, "What is the agreement price for each product on agreement 0000012345?")
    assert out.status == "ok" and out.strategy == "base_tables" and "dbo.fact_agreement_item" in out.objects, out


def test_grounding_asks_when_price_is_ambiguous(runner: PromptRunner, retriever: Retriever) -> None:
    out = ground(runner, retriever, "What's the price of SKU 12345?")
    assert out.status == "needs_clarification" and out.clarifying_question, out


def test_grounding_uses_an_earlier_clarification(runner: PromptRunner, retriever: Retriever) -> None:
    out = ground(runner, retriever, "What's the price of SKU 12345?", [{"term": "price", "meaning": "agreement price"}])
    assert out.status == "ok" and "dbo.fact_agreement_item" in out.objects, out


@pytest.mark.parametrize("question", ["Show churn rate by sales rep", "Join claims to dim_agreement_item"])
def test_grounding_not_documented(runner: PromptRunner, retriever: Retriever, question: str) -> None:
    out = ground(runner, retriever, question)
    assert out.status == "not_documented" and out.not_documented_reason, out


@pytest.mark.parametrize("question", [
    "What is the agreement price for each product on agreement 0000012345?",
    "What was revenue in the last 12 months by agreement and product?",
    "What are the rebate and admin fee on agreement 0000012347?",
    "Which contracts expire next quarter?",
])
def test_generated_sql_validates_and_runs(runner: PromptRunner, retriever: Retriever, ontology: Ontology,
                                          sql_settings: McpSettings, question: str) -> None:
    ctx = retriever.retrieve(question)
    grounding = ground(runner, retriever, question)
    assert grounding.status == "ok", grounding
    gen = runner.invoke("SQL_GENERATION_PROMPT", {
        "question": question, "context_yaml": ctx.to_prompt_yaml(), "row_cap": 500,
        "grounding": grounding.model_dump(mode="json"), **NO_CONVO})
    assert isinstance(gen, SqlGeneration)
    result = validate_sql(gen.sql, ontology)
    assert result.ok, (gen.sql, result.codes())
    assert execute_readonly(gen.sql, settings=sql_settings, onto=ontology).row_count > 0, gen.sql
