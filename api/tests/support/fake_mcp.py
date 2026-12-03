"""A scripted stand-in for the MCP server (the API tests never import the MCP project).

Every reply is first checked against the tool's output schema as the real server publishes it
(``tests/fixtures/mcp/mcp_tools.json``), so a fake reply the real server could never send fails the test.
Replies are scripted per tool (consumed in order) or come from the defaults below; ``McpError`` instances
in a script are raised instead (an unreachable server).
"""
from __future__ import annotations

import base64
import hashlib
import json
from collections import defaultdict, deque
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator

from nl2sql_api.graph.mcp_gateway import (
    REPORT_TOOLS,
    DescribeOut,
    McpError,
    ProcedureOut,
    QueryOut,
    OntologyStatusOut,
    ReportFileOut,
    ResolveOut,
    ValidateOut,
)

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures" / "mcp"
TOOLS = json.loads((FIXTURES / "mcp_tools.json").read_text(encoding="utf-8"))
CONTEXT_YAML = json.loads((FIXTURES / "grounding_contexts.json").read_text(encoding="utf-8"))["Q1"]["context_yaml"]

PROC = "dbo.usp_CPQ_DiscountComparison"
CONTEXT: dict[str, Any] = {
    "status": "ok",
    "ambiguities": [{"topic": "price", "default": None, "options": {
        "agreement price": "fact_agreement_item.AGREEMENT_DERIVED_EA_AMOUNT with ZBPR",
        "realized price or ASP": "SUM(CLAIM_SUB_TOTAL_2)/SUM(CLAIM_DERIVED_EA_QTY)",
        "list price": "dim_price_list.PROD_DERIVED_EA_LIST_PRICE"}}],
    "metrics": [{"name": "agreement_product_price_per_ea", "definition": {
        "formula": "dbo.fact_agreement_item.AGREEMENT_DERIVED_EA_AMOUNT", "filter": "CONDITION_TYPE = 'ZBPR'"}}],
    "join_plan": {"steps": [{"left": "Agreement", "right": "AgreementItem",
                             "condition": "dbo.dim_agreement_header.AGREEMENT_NUM = dbo.fact_agreement_item.AGREEMENT_NUM"}]},
    "views": [{"view": "dbo.vw_base6_price", "purpose": "Latest Base Level 6 product price.", "queryable": False,
               "available_locally": False, "columns": []}],
    "procedures": [{"procedure": PROC, "purpose": "Compare discounts with comparable agreements.", "executable": True,
                    "parameters": [{"name": "AGREEMENT_NUM", "type": "varchar(10)"},
                                   {"name": "DISCOUNT_PCT", "type": "decimal(5,2)"}]}],
}
COLUMNS = ["AGREEMENT_PROD_NUM", "AGREEMENT_DERIVED_EA_AMOUNT"]
ROWS = [["000000000000100001", 32.12], ["000000000000100007", 22.61], ["000000000000100010", 208.53]]


def resolve_ok(**over: Any) -> dict[str, Any]:
    return {"status": "ok", "not_documented": [], "context": CONTEXT, "context_yaml": CONTEXT_YAML,
            "core_objects": ["dbo.fact_agreement_item"], "objects": ["dbo.fact_agreement_item"], **over}


def query_ok(rows: list[list[Any]] | None = None, **over: Any) -> dict[str, Any]:
    rows = ROWS if rows is None else rows
    return {"status": "ok", "columns": COLUMNS, "rows": rows, "row_count": len(rows), "truncated": False,
            "row_cap": 500, "sql": "SELECT TOP (500) i.AGREEMENT_PROD_NUM, i.AGREEMENT_DERIVED_EA_AMOUNT FROM dbo.fact_agreement_item AS i",
            "as_of": "2026-12-03", "data_through": "2026-10-19", "data_mode": "local_mirror", "elapsed_ms": 4,
            "errors": [], "warnings": [], "objects": ["dbo.fact_agreement_item"], "error": None, **over}


def query_status(status: str, error: str | None = None, errors: list[dict] | None = None) -> dict[str, Any]:
    return {"status": status, "columns": [], "rows": [], "row_count": 0, "truncated": False, "data_mode": "local_mirror",
            "errors": errors or [], "warnings": [], "objects": [], "error": error}


def invalid(code: str = "UNKNOWN_COLUMN", message: str = "column X is not documented") -> dict[str, Any]:
    return {"status": "invalid", "errors": [{"code": code, "severity": "error", "message": message}], "warnings": [],
            "objects": [], "columns": []}


def procedure(status: str, **over: Any) -> dict[str, Any]:
    base = {"status": status, "procedure": PROC, "result_sets": [], "missing": [], "unknown": [], "message": None,
            "data_mode": "local_mirror"}
    if status == "ok":
        base["result_sets"] = [{"columns": ["PRODUCT", "DISCOUNT"], "rows": [["p1", 2.5], ["p2", 3.0]], "row_count": 2,
                                "truncated": False}]
        base["data_mode"] = "fabric"
    return {**base, **over}


def describe_ok(name: str) -> dict[str, Any]:
    return {"status": "ok", "query": name, "message": None, "matches": [{
        "kind": "condition_code", "name": name, "object": "dbo.fact_agreement_item",
        "definition": {"meaning": "Membership", "columns": {"customer": "AGREEMENT_CUST_NUM"}}}]}


def describe_none(name: str) -> dict[str, Any]:
    return {"status": "not_documented", "query": name, "matches": [], "message": f"NOT_DOCUMENTED: {name}"}


def report_file(fmt: str, spec: dict[str, Any]) -> dict[str, Any]:
    content = f"%{fmt} {spec['title']}".encode()
    return {"status": "ok", "format": fmt, "file_name": f"report.{fmt}",
            "content_type": "application/pdf" if fmt == "pdf" else "application/vnd.ms-powerpoint",
            "size_bytes": len(content), "sha256": hashlib.sha256(content).hexdigest(), "pages": 3,
            "content_base64": base64.b64encode(content).decode()}


def status_ok(**kw: Any) -> dict[str, Any]:
    return {"status": "ok", "ontology_name": "fabric_gold", "ontology_version": "1.0", "data_mode": "local_mirror",
            "data_through": "2026-10-19", "findings": 3, "waived": 3, "unwaived": [], "stale_waivers": [],
            "index_mode": "vector", "index_documents": 120, **kw}


class FakeMcp:
    def __init__(self) -> None:
        self.scripts: dict[str, deque] = defaultdict(deque)
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def script(self, tool: str, *replies: Any) -> FakeMcp:
        self.scripts[tool].extend(replies)
        return self

    def calls_to(self, tool: str) -> list[dict[str, Any]]:
        return [args for name, args in self.calls if name == tool]

    def _reply(self, tool: str, args: dict[str, Any], default) -> dict[str, Any]:
        self.calls.append((tool, args))
        reply = self.scripts[tool].popleft() if self.scripts[tool] else default
        if callable(reply):
            reply = reply(args)
        if isinstance(reply, McpError):
            raise reply
        errors = [e.message for e in Draft202012Validator(TOOLS[tool]["output_schema"]).iter_errors(reply)]
        assert not errors, f"fake {tool} reply breaks the MCP output schema: {errors[:3]}"
        return reply

    def resolve_ontology(self, question, clarifications):
        return ResolveOut.model_validate(self._reply("resolve_ontology", {"question": question,
                                                                          "clarifications": clarifications}, resolve_ok()))

    def describe_object(self, name):
        return DescribeOut.model_validate(self._reply("describe_object", {"name": name}, describe_none(name)))

    def validate_sql(self, sql, grounding):
        return ValidateOut.model_validate(self._reply("validate_sql", {"sql": sql, "grounding": grounding},
                                                      {"status": "ok", "errors": [], "warnings": [], "objects": [],
                                                       "columns": []}))

    def execute_readonly_sql(self, sql, grounding):
        return QueryOut.model_validate(self._reply("execute_readonly_sql", {"sql": sql, "grounding": grounding}, query_ok()))

    def execute_documented_procedure(self, procedure_name, params):
        return ProcedureOut.model_validate(self._reply("execute_documented_procedure",
                                                       {"procedure": procedure_name, "params": params},
                                                       procedure("unavailable_locally",
                                                                 message="UNAVAILABLE_LOCALLY: needs Fabric")))

    def generate_report(self, fmt, spec, results):
        tool = REPORT_TOOLS[fmt]
        errors = [e.message for e in Draft202012Validator(TOOLS[tool]["input_schema"]).iter_errors(
            {"spec": spec, "results": results})]
        assert not errors, f"{tool} input breaks the MCP input schema: {errors[:3]}"
        return ReportFileOut.model_validate(self._reply(tool, {"spec": spec, "results": results}, report_file(fmt, spec)))

    def ontology_status(self):
        return OntologyStatusOut.model_validate(self._reply("ontology_status", {}, status_ok()))
