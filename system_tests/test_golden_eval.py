"""Golden eval harness checks + optional real-LLM run (Phase 13).

Default suite: loads ``eval/golden_questions.yml`` and scores canned outcomes (offline).
``pytest -m real_llm``: runs a short slice (Q1, Q10, Q11, Q13) against a live MCP + chat model.
"""
from __future__ import annotations

import socket
import sys
import tempfile
import threading
import time
from pathlib import Path

import pytest
import uvicorn

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from eval.models import load_suite
from eval.scoring import QuestionOutcome, score_run

pytestmark = [pytest.mark.env_local]


@pytest.fixture(scope="module")
def suite():
    return load_suite(REPO / "eval" / "golden_questions.yml")


@pytest.mark.gate_pr
def test_golden_suite_loads_fifteen(suite) -> None:
    assert len(suite.questions) == 15
    assert suite.by_id("Q11").documented_gap and suite.by_id("Q10").should_clarify


@pytest.mark.gate_pr
def test_scoring_rejects_empty_run(suite) -> None:
    report = score_run(suite, [], app_env="local", overlay_state="no_overlays")
    assert not report.passed
    nl05 = next(m for m in report.metrics if m.id == "NL-05")
    assert nl05.value["recall"] == 0.0


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="module")
def mcp_url(ontology):
    from fabric_mcp.config import Settings as McpSettings
    from fabric_mcp.ontology.retriever import Retriever
    from fabric_mcp.server import create_server

    settings = McpSettings(_env_file=None, APP_ENV="local")
    app = create_server(settings, onto=ontology, retriever=Retriever(ontology)).http_app(path="/mcp")
    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.time() + 20
    while not server.started:
        assert time.time() < deadline
        time.sleep(0.05)
    yield f"http://127.0.0.1:{port}/mcp"
    server.should_exit = True
    thread.join(timeout=10)


@pytest.mark.real_llm
@pytest.mark.gate_rel
def test_golden_eval_smoke_real_llm(suite, mcp_url, tmp_path_factory) -> None:
    from eval.runner import RunConfig, run_suite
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
    from nl2sql_api.llm.factory import LLMConfigError
    from nl2sql_api.prompts.runner import runner_from_settings

    tmp = tmp_path_factory.mktemp("eval_real")
    settings = ApiSettings(
        _env_file=REPO / "api" / ".env",
        MCP_SERVER_URL=mcp_url,
        CONTEXT_DB_PATH=tmp / "ctx.sqlite",
        CHECKPOINT_DB_PATH=tmp / "cp.sqlite",
        RESULTS_DIR=tmp / "results",
        EXPORTS_DIR=tmp / "exports",
    )
    try:
        llm = runner_from_settings(settings)
    except LLMConfigError as exc:
        pytest.skip(f"no chat model: {exc}")

    upgrade(get_context_engine(settings))
    deps = Deps(settings=settings, llm=llm, mcp=HttpMcpGateway(mcp_url, timeout_s=120),
                store=TurnStore(session_factory(settings)), results=ResultStore(settings.RESULTS_DIR),
                counter=TokenCounter(settings.LLM_CHAT_MODEL))
    workflow = Workflow(deps, cp.get_checkpointer(settings))
    try:
        report, outcomes = run_suite(
            workflow, suite, RunConfig(app_env="local", overlay_state="no_overlays"),
            question_ids=["Q1", "Q10", "Q11", "Q13"],
        )
    finally:
        cp.close_checkpointers()
        ce.dispose_engines()

    by_id = {o.id: o for o in outcomes}
    assert by_id["Q1"].status == "answered", by_id["Q1"]
    assert by_id["Q10"].status == "needs_input", by_id["Q10"]
    assert by_id["Q11"].status == "not_documented", by_id["Q11"]
    assert by_id["Q13"].status == "answered", by_id["Q13"]
    # Full-suite targets are not asserted here (only a slice); smoke proves the runner path.
    assert report.questions
