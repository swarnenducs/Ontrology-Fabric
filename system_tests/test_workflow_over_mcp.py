"""The API's workflow against the real MCP server over streamable HTTP (local mirror, no Azure).

The MCP server runs in a background uvicorn thread on a free loopback port; the API side uses its production
gateway (``HttpMcpGateway``) and a scripted LLM, so the test is deterministic and costs no tokens. It checks
the contract end to end: resolve → validate → execute on the mirror → answer, then a real PDF export and the
NOT_DOCUMENTED path, all through the MCP tools.
"""
from __future__ import annotations

import socket
import threading
import time
from pathlib import Path
from typing import Any

import pytest
import uvicorn

from fabric_mcp.config import Settings as McpSettings
from fabric_mcp.ontology.loader import Ontology
from fabric_mcp.ontology.retriever import Retriever
from fabric_mcp.server import create_server
from nl2sql_api.config import Settings as ApiSettings
from nl2sql_api.db import checkpointer as cp
from nl2sql_api.db import context_engine as ce
from nl2sql_api.db.context_engine import get_context_engine, session_factory
from nl2sql_api.db.migrate import upgrade
from nl2sql_api.graph.mcp_gateway import HttpMcpGateway
from nl2sql_api.graph.nodes import Deps
from nl2sql_api.graph.results import ResultStore
from nl2sql_api.graph.store import TurnStore
from nl2sql_api.graph.tokens import TokenCounter
from nl2sql_api.graph.workflow import Workflow
from nl2sql_api.prompts.prompt_registry import get_prompt

pytestmark = [pytest.mark.env_local, pytest.mark.gate_pr]

Q1 = "What is the agreement price for each product on agreement 0000012345?"
PRICES = ("SELECT i.AGREEMENT_NUM, i.AGREEMENT_PROD_NUM, i.AGREEMENT_DERIVED_EA_AMOUNT "
          "FROM dbo.fact_agreement_item AS i "
          "WHERE i.CONDITION_TYPE = 'ZBPR' AND i.AGREEMENT_NUM = '0000012345' AND ISNULL(i.AGREEMENT_DEL_IND, '') <> 'X' "
          "ORDER BY i.AGREEMENT_PROD_NUM")


class ScriptedLLM:
    """Answers each prompt from a function of its payload (the API's StubLLM lives in api/tests)."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def invoke(self, prompt: str, payload: dict[str, Any], output_model=None):
        self.calls.append((prompt, payload))
        model = output_model or get_prompt(prompt).output_model
        return model.model_validate(self._answer(prompt, payload))

    @staticmethod
    def _answer(prompt: str, p: dict[str, Any]) -> dict[str, Any]:
        if prompt == "INTENT_ROUTER_PROMPT":
            return {"intent": "export_pdf"} if "export" in p["question"].lower() else {"intent": "data_query"}
        if prompt == "GROUNDING_PROMPT":
            return {"status": "ok", "strategy": "base_tables", "objects": ["dbo.fact_agreement_item"],
                    "metrics": ["agreement_product_price_per_ea"],
                    "business_terms": [{"term": "price", "mapped_to": "agreement price (ZBPR)", "confidence": 0.9}]}
        if prompt == "SQL_GENERATION_PROMPT":
            return {"sql": PRICES, "objects_used": ["dbo.fact_agreement_item"],
                    "metrics_used": ["agreement_product_price_per_ea"]}
        if prompt == "ANSWER_SYNTHESIS_PROMPT":
            return {"answer": f"{p['row_count']} products are priced on agreement 0000012345."}
        if prompt == "DOCUMENT_PLANNER_PROMPT":
            r = p["results"][0]
            t = r["trace"]
            return {"title": "Agreement prices", "sections": [
                {"heading": "Prices", "kind": "table", "request_id": r["request_id"]},
                {"heading": "Price per product", "kind": "chart", "request_id": r["request_id"],
                 "chart": {"type": "bar", "x": "AGREEMENT_PROD_NUM", "y": ["AGREEMENT_DERIVED_EA_AMOUNT"]}}],
                "definitions_and_method": [{"request_id": r["request_id"], "question": r["question"],
                                            "objects": t["objects"], "formulas": t["formulas"], "filters": t["filters"],
                                            "as_of": t["as_of"], "data_mode": t["data_mode"]}]}
        raise AssertionError(f"unexpected prompt {prompt}")


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="module")
def mcp_url(ontology: Ontology):
    settings = McpSettings(_env_file=None, APP_ENV="local")
    app = create_server(settings, onto=ontology, retriever=Retriever(ontology)).http_app(path="/mcp")
    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.time() + 20
    while not server.started:
        assert time.time() < deadline, "MCP server did not start"
        time.sleep(0.05)
    yield f"http://127.0.0.1:{port}/mcp"
    server.should_exit = True
    thread.join(timeout=10)


@pytest.fixture
def workflow(mcp_url: str, tmp_path: Path):
    settings = ApiSettings(_env_file=None, APP_ENV="local", JWT_DEV_SECRET="s" * 40, MCP_SERVER_URL=mcp_url,
                           CONTEXT_DB_PATH=tmp_path / "ctx.sqlite", CHECKPOINT_DB_PATH=tmp_path / "cp.sqlite",
                           RESULTS_DIR=tmp_path / "results", EXPORTS_DIR=tmp_path / "exports")
    upgrade(get_context_engine(settings))
    deps = Deps(settings=settings, llm=ScriptedLLM(), mcp=HttpMcpGateway(mcp_url, timeout_s=60),
                store=TurnStore(session_factory(settings)), results=ResultStore(settings.RESULTS_DIR),
                counter=TokenCounter())
    yield Workflow(deps, cp.get_checkpointer(settings))
    cp.close_checkpointers()
    ce.dispose_engines()


def test_question_to_answer_and_pdf_over_mcp(workflow: Workflow, tmp_path: Path) -> None:
    out = workflow.run_turn("sys-1", "user-1", Q1)
    assert out.status == "answered", out.answer
    # business words first; 19 rows > the 10-row chat preview, so the answer ends with the Excel offer
    assert out.answer.startswith("19 products are priced on agreement 0000012345.")
    assert out.answer.endswith("Would you like all 19 rows in Excel?")
    assert out.trace["objects"] == ["dbo.fact_agreement_item"] and out.trace["data_mode"] == "local_mirror"
    assert out.trace["as_of"] and "TOP 500" in out.trace["sql"]  # the server capped the rows

    export = workflow.run_turn("sys-1", "user-1", "Export these prices to PDF")
    assert export.status == "exported", export.answer
    (info,) = export.files
    pdf = (tmp_path / "exports" / "user-1" / "sys-1" / f"{info['file_id']}.pdf").read_bytes()  # <user>/<session>/
    assert pdf.startswith(b"%PDF") and info["pages"] >= 2


def test_not_documented_over_mcp(workflow: Workflow) -> None:
    out = workflow.run_turn("sys-2", "user-1", "What is the churn rate of dim_agreement_item customers?")
    assert out.status == "not_documented" and out.answer.startswith("NOT_DOCUMENTED")
    llm: ScriptedLLM = workflow.deps.llm
    assert [p for p, _ in llm.calls] == ["INTENT_ROUTER_PROMPT"]  # retrieval refused it before any guess
