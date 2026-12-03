"""The API and the MCP server share no code, so the report plan the API builds must fit the MCP tool's input
schema as the server publishes it (tests/fixtures/mcp/mcp_tools.json, exported by the MCP project and kept
current by system_tests/test_contract_fixtures.py)."""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

from nl2sql_api.prompts.models import ReportDocumentSpec
from tests.support.prompt_samples import VALID_OUTPUTS

pytestmark = [pytest.mark.env_local, pytest.mark.gate_pr]

TOOLS = json.loads((Path(__file__).resolve().parents[1] / "fixtures" / "mcp" / "mcp_tools.json").read_text("utf-8"))
REPORT_TOOLS = ("generate_ppt_report", "generate_pdf_report")

FULL_PLAN = {
    "title": "Agreement prices", "subtitle": "Q4",
    "sections": [
        {"heading": "Summary", "kind": "text", "text": "Two products."},
        {"heading": "Points", "kind": "bullets", "bullets": ["a", "b"]},
        {"heading": "Prices", "kind": "table", "request_id": "r-1"},
        {"heading": "Share", "kind": "chart", "request_id": "r-1", "chart": {"type": "pie", "x": "P", "y": ["V"]}},
    ],
    "definitions_and_method": [{"request_id": "r-1", "question": "q", "objects": ["dbo.fact_agreement_item"],
                                "formulas": ["f"], "filters": ["x = 1"], "as_of": "2026-10-19",
                                "data_mode": "local_mirror"}],
}


def _spec_validator(tool: str) -> Draft202012Validator:
    return Draft202012Validator(TOOLS[tool]["input_schema"]["properties"]["spec"])


def test_the_tools_the_api_calls_exist_and_are_read_only() -> None:
    expected = {"resolve_ontology", "describe_object", "validate_sql", "execute_readonly_sql",
                "execute_documented_procedure", *REPORT_TOOLS, "ontology_status"}
    assert set(TOOLS) == expected
    assert all(TOOLS[t]["annotations"].get("readOnlyHint") for t in expected)


@pytest.mark.parametrize("tool", REPORT_TOOLS)
@pytest.mark.parametrize("plan", [FULL_PLAN, VALID_OUTPUTS["DOCUMENT_PLANNER_PROMPT"]], ids=["full", "sample"])
def test_api_report_plan_fits_the_mcp_schema(tool: str, plan: dict) -> None:
    spec = ReportDocumentSpec.model_validate(plan).model_dump(mode="json")
    errors = [e.message for e in _spec_validator(tool).iter_errors(spec)]
    assert errors == []


@pytest.mark.parametrize("tool", REPORT_TOOLS)
def test_mcp_schema_rejects_what_the_api_model_rejects(tool: str) -> None:
    validator = _spec_validator(tool)
    assert not validator.is_valid({**FULL_PLAN, "definitions_and_method": []})  # the method page is mandatory
    assert not validator.is_valid({**FULL_PLAN, "sections": []})
    assert not validator.is_valid({**FULL_PLAN, "extra": 1})


@pytest.mark.parametrize("tool", REPORT_TOOLS)
def test_report_results_carry_rows_inline(tool: str) -> None:
    results = TOOLS[tool]["input_schema"]["properties"]["results"]
    item = results["items"]
    assert set(item["required"]) >= {"request_id", "columns", "rows"}
