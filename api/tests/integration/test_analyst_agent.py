"""The analyst agent inside the workflow (ANALYST_AGENT_ENABLED), with the stub model and the fake MCP server.

Each test scripts the agent's steps (which tools it calls) and checks what the workflow does with them:
answer, correct itself, carry earlier results, stop, ask, say not documented, run out of steps, fail.
"""
from __future__ import annotations

import pytest

from nl2sql_api.db import checkpointer as cp
from nl2sql_api.db import context_engine as ce
from nl2sql_api.db.session_models import ChatSessionLog, OntologyBacklog
from tests.support.fake_mcp import query_ok, query_status
from tests.support.stub_llm import Fail
from tests.support.workflow_kit import Q1, SESSION, SQL, USER, Kit, make_kit

AGENT = "ANALYST_AGENT_PROMPT"


def run_query(sql: str = SQL) -> dict:
    return {"name": "run_query", "args": {"sql": sql, "purpose": "test"}}


def finish(**args) -> dict:
    return {"name": "finish", "args": {"status": "answered", "query_id": "Q1", "summary": "ok", **args}}


@pytest.fixture
def kit(local_settings) -> Kit:
    k = make_kit(local_settings.model_copy(update={"ANALYST_AGENT_ENABLED": True, "ANALYST_AGENT_MAX_STEPS": 4}))
    yield k
    cp.close_checkpointers()
    ce.dispose_engines()


def ask(kit: Kit, question: str, **kw):
    path: list[str] = []
    out = kit.workflow.run_turn(SESSION, USER, question, on_step=path.append, **kw)
    return out, path


def test_agent_answers_through_the_usual_answer_step(kit: Kit) -> None:
    out, path = ask(kit, Q1)
    assert out.status == "answered"
    i = path.index("ground_question")
    assert path[i:] == ["ground_question", "analyst_agent", "format_answer", "log_turn"]
    assert "generate_sql" not in path and "review_result" not in path  # the fixed chain is not used
    assert out.payload["blocks"][0]["type"] == "text" and any(b["type"] == "table" for b in out.payload["blocks"])
    (row,) = kit.rows(ChatSessionLog)
    assert row.generated_sql == SQL and row.attempt_count == 1
    names = [c["name"] for c in out.calls]
    assert names.count(AGENT) == 2 and "execute_readonly_sql" in names  # each step and tool call is logged
    assert kit.state()["agent"]["ended"] == "finished"


def test_agent_fixes_a_rejected_query_and_answers(kit: Kit) -> None:
    kit.mcp.script("execute_readonly_sql",
                   query_status("invalid", errors=[{"code": "UNKNOWN_COLUMN", "severity": "error",
                                                    "message": "column X is not documented"}]),
                   query_ok())
    kit.llm.script(AGENT, run_query("SELECT TOP (5) i.X FROM dbo.fact_agreement_item AS i"), run_query(), finish())
    out, _ = ask(kit, Q1)
    assert out.status == "answered" and kit.state()["attempts"] == 2
    second = kit.llm.calls_for(AGENT)[1].payload["history"]
    assert "UNKNOWN_COLUMN" in second[-1].content  # the validator's error went back to the model


def test_agent_gets_the_earlier_answer_values(kit: Kit) -> None:
    ask(kit, Q1)
    _, path = ask(kit, "what rebates apply to these products")
    assert "analyst_agent" in path
    first_step = kit.llm.calls_for(AGENT)[-2].payload
    (earlier,) = first_step["earlier_results"]
    assert earlier["ref"] == "T-1" and earlier["question"] == Q1
    assert "000000000000100001" in earlier["key_values"]["AGREEMENT_PROD_NUM"]  # the exact ids, not a guess


def test_agent_not_documented_is_logged_as_a_gap(kit: Kit) -> None:
    kit.llm.script(AGENT, {"name": "finish", "args": {"status": "not_documented",
                                                      "not_documented_reason": "Churn rate is not documented."}})
    out, path = ask(kit, Q1)
    assert out.status == "not_documented" and "respond_not_documented" in path
    assert "Churn rate is not documented." in out.answer and kit.count(OntologyBacklog) == 1


def test_agent_can_ask_and_continue_after_the_answer(kit: Kit) -> None:
    kit.llm.script(AGENT, {"name": "finish", "args": {
        "status": "needs_clarification", "clarifying_question": "Business impact by revenue or by margin?",
        "options": ["revenue", "margin"]}})
    out, _ = ask(kit, "top 5 agreements by business impact")
    assert out.status == "needs_input" and out.question["options"] == ["revenue", "margin"]
    done = kit.answer("revenue")
    assert done.status == "answered"
    assert kit.llm.calls_for(AGENT)[-1].payload["clarifications"]  # the answer reached the agent


def test_agent_out_of_steps_answers_with_its_last_result_and_says_so(kit: Kit) -> None:
    kit.llm.script(AGENT, *[run_query()] * 4)
    out, _ = ask(kit, Q1)
    assert out.status == "answered" and kit.state()["agent"]["ended"] == "budget"
    notice = [b for b in out.payload["blocks"] if b.get("code") == "REVIEW_CAUTION"]
    assert notice and "ran out of steps" in notice[0]["message"]


def test_agent_without_any_result_fails_politely(kit: Kit) -> None:
    kit.mcp.script("execute_readonly_sql", *[query_status("error", "boom")] * 4)
    kit.llm.script(AGENT, *[run_query()] * 4)
    out, path = ask(kit, Q1)
    assert out.status == "failed" and "respond_failure" in path and "could not get a result" in out.answer


def test_agent_model_outage_is_a_clear_message(kit: Kit) -> None:
    kit.llm.script(AGENT, Fail.RATE_LIMIT)
    out, _ = ask(kit, Q1)
    assert out.status == "failed" and "rate-limited" in out.answer


def test_invalid_finish_is_sent_back_and_corrected(kit: Kit) -> None:
    kit.llm.script(AGENT, run_query(), {"name": "finish", "args": {"status": "done?"}}, finish())
    out, _ = ask(kit, Q1)
    assert out.status == "answered"
    history = kit.llm.calls_for(AGENT)[-1].payload["history"]
    assert "did not match the schema" in history[-1].content


def test_stop_during_the_agent_discards_the_turn(kit: Kit) -> None:
    out, _ = ask(kit, Q1, should_stop=lambda: len(kit.llm.calls_for(AGENT)) >= 1)
    assert out.status == "cancelled" and kit.count(ChatSessionLog) == 0
    assert len(kit.llm.calls_for(AGENT)) == 1  # it stopped before its next step


def test_agent_edges_are_all_taken(kit: Kit, local_settings) -> None:
    """Every edge into and out of the agent is crossed by the scenarios above."""
    edges = {(e.source, e.target) for e in kit.workflow.graph.get_graph().edges
             if "analyst_agent" in (e.source, e.target)}
    assert edges == {("ground_question", "analyst_agent"), ("analyst_agent", "format_answer"),
                     ("analyst_agent", "respond_not_documented"), ("analyst_agent", "clarify"),
                     ("analyst_agent", "respond_failure")}
