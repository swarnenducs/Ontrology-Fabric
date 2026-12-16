"""Every branch of the workflow diagram (plan.md §11) with the stub LLM and the fake MCP server.

``SCENARIOS`` drive one conversation each and record the node path. Each scenario is a test of its own
outcome; ``test_every_graph_edge_is_taken`` then checks that, together, they cross every edge of the
compiled graph (Phase 9 exit: graph branch coverage 100%).
"""
from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest

from nl2sql_api.db import checkpointer as cp
from nl2sql_api.db import context_engine as ce
from nl2sql_api.db.session_models import ChatSessionLog, ExportFile, OntologyBacklog, SessionSummary
from nl2sql_api.graph.mcp_gateway import McpError
from nl2sql_api.graph.workflow import Workflow
from tests.support.fake_mcp import ROWS, describe_ok, invalid, procedure, query_ok, query_status, resolve_ok
from tests.support.stub_llm import Fail
from tests.support.workflow_kit import NEEDS_CLARIFICATION, Q1, SESSION, USER, Kit, make_kit

pytestmark = [pytest.mark.env_local, pytest.mark.gate_pr]

PROC_Q = "Run the discount comparison for agreement 0000012345"
EDGES_TAKEN: set[tuple[str, str]] = set()


@pytest.fixture
def kit(local_settings) -> Kit:
    k = make_kit(local_settings)
    yield k
    cp.close_checkpointers()
    ce.dispose_engines()


def run(kit: Kit, question: str, *replies: str) -> tuple[Any, list[str]]:
    """One turn (plus answers to any interrupts); returns the outcome and the node path taken."""
    graph = kit.workflow.graph
    config = Workflow.config(SESSION, USER)
    path = ["__start__"]
    payload: Any = {"question": question}
    pending = list(replies)
    while True:
        for chunk in graph.stream(payload, config, stream_mode="updates"):
            path.extend(k for k in chunk if k != "__interrupt__")
        snap = graph.get_state(config)
        if not snap.interrupts:
            break
        assert pending, f"unexpected question: {snap.interrupts[0].value}"
        from langgraph.types import Command

        payload = Command(resume={"answer": pending.pop(0)})
    path.append("__end__")
    EDGES_TAKEN.update(zip(path, path[1:]))
    state = snap.values
    return state, path


# ---------------------------------------------------------------------- data query


def test_data_query_happy_path(kit: Kit) -> None:
    state, path = run(kit, Q1)
    assert path == ["__start__", "manage_context", "build_turn_context", "intent_router", "ground_question",
                    "plan_strategy", "generate_sql", "validate_sql", "execute_sql", "review_result", "format_answer", "log_turn",
                    "__end__"]
    assert state["status"] == "answered" and state["answer"] == "3 products are priced."
    trace = state["grounding_trace"]
    assert trace["objects"] == ["dbo.fact_agreement_item"] and trace["as_of"] == "2026-10-19"
    assert trace["formulas"] == ["dbo.fact_agreement_item.AGREEMENT_DERIVED_EA_AMOUNT"]
    assert trace["filters"] == ["CONDITION_TYPE = 'ZBPR'"] and trace["data_mode"] == "local_mirror"
    assert state["turn_results"][0]["result_ref"] == f"{SESSION}/{state['request_id']}"
    assert "rows" not in state["turn_results"][0] and len(state["result"]["preview"]) == 3
    (log,) = kit.rows(ChatSessionLog)
    assert log.request_id == state["request_id"] and log.row_count == 3 and log.attempt_count == 1
    assert kit.mcp.calls_to("validate_sql")[0]["grounding"]["agreement_price_requested"] is True
    kinds = {(c.get("kind"), c.get("name")) for c in (log.call_log or [])}
    assert ("llm", "INTENT_ROUTER_PROMPT") in kinds and ("mcp", "resolve_ontology") in kinds
    assert ("mcp", "execute_readonly_sql") in kinds and ("llm", "ANSWER_SYNTHESIS_PROMPT") in kinds
    assert state.get("call_log") and all(c.get("status") == "ok" for c in state["call_log"])


def test_clarification_interrupts_and_resumes_on_the_same_thread(kit: Kit) -> None:
    kit.llm.script("GROUNDING_PROMPT", NEEDS_CLARIFICATION)
    out = kit.ask("What is the price for agreement 0000012345?")
    assert out.status == "needs_input" and out.question["options"][0] == "agreement price"
    assert kit.workflow.pending(SESSION, USER)["question"] == "Which price do you mean?"
    done = kit.answer("agreement price")
    assert done.status == "answered" and done.request_id == out.request_id and kit.workflow.pending(SESSION, USER) is None
    kit.llm.script("GROUNDING_PROMPT", NEEDS_CLARIFICATION)
    state, path = run(kit, "What is the price for agreement 0000012345?", "agreement price")
    assert "clarify" in path and path.count("ground_question") == 2 and state["status"] == "answered"
    assert {"term": "price", "meaning": "agreement price"} in state["clarifications"]
    assert kit.mcp.calls_to("resolve_ontology")[-1]["clarifications"] == [{"term": "price", "meaning": "agreement price"}]


def test_too_many_clarifications_end_the_turn(kit: Kit) -> None:
    kit.llm.script("GROUNDING_PROMPT", *[NEEDS_CLARIFICATION] * 4)
    state, path = run(kit, "price?", "not sure", "still not sure", "no idea")
    assert path[-3:] == ["respond_failure", "log_turn", "__end__"] and "rephrase" in state["answer"]


def test_mcp_not_documented(kit: Kit) -> None:
    kit.mcp.script("resolve_ontology", resolve_ok(status="not_documented", not_documented=["churn rate"]))
    state, path = run(kit, "What is the churn rate?")
    assert path[4:] == ["ground_question", "respond_not_documented", "log_turn", "__end__"]
    assert state["status"] == "not_documented" and state["answer"].startswith("NOT_DOCUMENTED")
    (row,) = kit.rows(OntologyBacklog)
    assert row.requested_concept == "churn rate" and "churn" in row.reason
    assert kit.llm.calls_for("GROUNDING_PROMPT") == []  # nothing is guessed


def test_grounding_not_documented(kit: Kit) -> None:
    kit.llm.script("GROUNDING_PROMPT", {"status": "not_documented", "not_documented_reason": "no margin target"})
    state, _ = run(kit, "What is the margin target?")
    assert state["status"] == "not_documented" and "no margin target" in state["answer"]


def test_validation_error_is_corrected(kit: Kit) -> None:
    kit.mcp.script("validate_sql", invalid())
    state, path = run(kit, Q1)
    assert path.count("validate_sql") == 2 and "correct_sql" in path and state["status"] == "answered"
    (call,) = kit.llm.calls_for("SQL_CORRECTION_PROMPT")
    assert call.payload["validation_issues"][0]["code"] == "UNKNOWN_COLUMN" and call.payload["attempt"] == 2
    assert state["attempts"] == 2 and kit.rows(ChatSessionLog)[0].validation_issues[0]["code"] == "UNKNOWN_COLUMN"


def test_db_error_is_corrected(kit: Kit) -> None:
    kit.mcp.script("execute_readonly_sql", query_status("error", "Invalid column name 'X'"))
    state, path = run(kit, Q1)
    assert path[path.index("execute_sql") + 1] == "correct_sql" and state["status"] == "answered"
    assert kit.llm.calls_for("SQL_CORRECTION_PROMPT")[0].payload["db_error"] == "Invalid column name 'X'"


def test_attempts_are_shared_between_validation_and_db_errors(kit: Kit) -> None:
    kit.mcp.script("validate_sql", invalid(), {"status": "ok", "errors": [], "warnings": [], "objects": [], "columns": []},
                   invalid())
    kit.mcp.script("execute_readonly_sql", query_status("timeout", "query timed out"))
    state, path = run(kit, Q1)
    assert state["attempts"] == 3 and path[-3:] == ["respond_failure", "log_turn", "__end__"]
    assert len(kit.llm.calls_for("SQL_GENERATION_PROMPT")) + len(kit.llm.calls_for("SQL_CORRECTION_PROMPT")) == 3
    assert "3 attempts" in state["answer"]


# ---------------------------------------------------------------------- result review
NO = {"answers_question": False, "problem": "The result lists one row per membership, not each class once.",
      "fix_hint": "Select the distinct class codes."}
REPEATS = [["C2"], ["C4"], ["C4"], ["C1"], ["C2"], ["C4"]]  # one column, 3 values over 6 rows


def test_reviewer_no_sends_the_query_back_once_with_the_reason(kit: Kit) -> None:
    kit.llm.script("RESULT_REVIEW_PROMPT", NO, {"answers_question": True})
    state, path = run(kit, Q1)
    i = path.index("review_result")
    assert path[i + 1] == "correct_sql" and path.count("execute_sql") == 2 and state["status"] == "answered"
    (call,) = kit.llm.calls_for("SQL_CORRECTION_PROMPT")
    assert call.payload["result_problem"] == f"{NO['problem']} {NO['fix_hint']}" and call.payload["db_error"] is None
    assert "Check this answer" not in str(state["answer_payload"]) and state["review"]["answers_question"]


def test_reviewer_no_twice_answers_with_a_caution_never_silently(kit: Kit) -> None:
    kit.llm.script("RESULT_REVIEW_PROMPT", NO, NO)
    state, path = run(kit, Q1)
    assert path.count("correct_sql") == 1 and path[-3:] == ["format_answer", "log_turn", "__end__"]
    notice = [b for b in state["answer_payload"]["blocks"] if b.get("code") == "REVIEW_CAUTION"]
    assert notice and notice[0]["level"] == "warning" and NO["problem"] in notice[0]["message"]
    assert "This may not fully answer your question" in state["answer"]
    assert NO["problem"] in " ".join(state["grounding_trace"]["caveats"])
    assert state["answer_payload"]["blocks"][0]["type"] == "text"  # the business explanation still leads


def test_code_check_catches_repeated_values_without_a_model_call(kit: Kit) -> None:
    one_col = query_ok(REPEATS, columns=["MEM_CLASS_OF_TRADE"])
    kit.mcp.script("execute_readonly_sql", one_col, one_col)
    state, path = run(kit, "what are the class of trades available now")
    assert kit.llm.calls_for("RESULT_REVIEW_PROMPT") == []  # the cheap check found it first
    assert "repeats the same 3 values" in kit.llm.calls_for("SQL_CORRECTION_PROMPT")[0].payload["result_problem"]
    assert state["review"]["caution"] and state["review"]["source"] == "checks"


def test_reviewer_outage_lets_the_answer_through(kit: Kit) -> None:
    kit.llm.script("RESULT_REVIEW_PROMPT", *[Fail.TIMEOUT] * 5)
    state, path = run(kit, Q1)
    assert state["status"] == "answered" and "correct_sql" not in path
    assert "REVIEW_CAUTION" not in str(state["answer_payload"])


def test_review_can_be_switched_off(kit: Kit, local_settings) -> None:
    off = make_kit(local_settings.model_copy(update={"ANSWER_REVIEW_ENABLED": False}))
    off.llm.script("RESULT_REVIEW_PROMPT", NO, NO)
    state, path = run(off, Q1)
    assert off.llm.calls_for("RESULT_REVIEW_PROMPT") == [] and "correct_sql" not in path


def test_db_errors_exhaust_the_attempts(kit: Kit) -> None:
    kit.mcp.script("execute_readonly_sql", *[query_status("error", "boom")] * 3)
    state, path = run(kit, Q1)
    assert path[-4:] == ["execute_sql", "respond_failure", "log_turn", "__end__"] and "boom" in state["answer"]


def test_unsupported_locally_is_not_retried(kit: Kit) -> None:
    kit.mcp.script("execute_readonly_sql", query_status("unsupported_locally", "PERCENTILE_CONT needs Fabric"))
    state, _ = run(kit, Q1)
    assert state["status"] == "unavailable" and "PERCENTILE_CONT" in state["answer"]
    assert kit.llm.calls_for("SQL_CORRECTION_PROMPT") == []


def test_curated_view_falls_back_to_base_tables_when_not_queryable(kit: Kit) -> None:
    kit.llm.script("GROUNDING_PROMPT", {"status": "ok", "strategy": "curated_view", "objects": ["dbo.vw_base6_price"]})
    state, _ = run(kit, Q1)
    assert state["strategy"] == "base_tables"
    assert kit.llm.calls_for("SQL_GENERATION_PROMPT")[0].payload["grounding"]["strategy"] == "base_tables"


@pytest.mark.parametrize("where", ["INTENT_ROUTER_PROMPT", "GROUNDING_PROMPT", "SQL_GENERATION_PROMPT",
                                   "SQL_CORRECTION_PROMPT"])
def test_llm_failures_end_the_turn_cleanly(kit: Kit, where: str) -> None:
    if where == "SQL_CORRECTION_PROMPT":
        kit.mcp.script("validate_sql", invalid())
    kit.llm.fail_next(where, Fail.TIMEOUT)
    state, path = run(kit, Q1)
    assert state["status"] == "failed" and path[-3:] == ["respond_failure", "log_turn", "__end__"]
    assert "language model" in state["answer"] and kit.count(ChatSessionLog) == 1


@pytest.mark.parametrize("tool", ["resolve_ontology", "validate_sql", "execute_readonly_sql"])
def test_unreachable_mcp_server_ends_the_turn_cleanly(kit: Kit, tool: str) -> None:
    kit.mcp.script(tool, McpError("The data service is not reachable right now."))
    state, _ = run(kit, Q1)
    assert state["status"] == "failed" and state["answer"] == "The data service is not reachable right now."


def test_answer_synthesis_failure_still_answers_from_the_data(kit: Kit) -> None:
    kit.llm.fail_next("ANSWER_SYNTHESIS_PROMPT", Fail.MALFORMED_JSON)
    state, _ = run(kit, Q1)
    assert state["status"] == "answered" and state["answer"].startswith("I found 3 matching rows")
    assert state["answer_payload"]["blocks"][0]["type"] == "text"  # plain words come before the table


# ---------------------------------------------------------------------- procedures


def test_procedure_asks_for_missing_parameters_then_runs(kit: Kit) -> None:
    kit.llm.script("PROCEDURE_PARAM_PROMPT",
                   {"procedure": "x", "parameters": [{"name": "AGREEMENT_NUM", "value": "0000012345"}],
                    "missing": ["DISCOUNT_PCT"], "clarifying_question": "Which discount percentage?"})
    kit.mcp.script("execute_documented_procedure", procedure("ok"))
    state, path = run(kit, PROC_Q, "2.5")
    assert path[4:9] == ["ground_question", "collect_params", "clarify", "collect_params", "execute_procedure"]
    assert state["status"] == "answered" and state["grounding_trace"]["objects"] == ["dbo.usp_CPQ_DiscountComparison"]
    assert kit.mcp.calls_to("execute_documented_procedure")[0]["params"] == {"AGREEMENT_NUM": "0000012345",
                                                                            "DISCOUNT_PCT": "2.5"}
    second = kit.llm.calls_for("PROCEDURE_PARAM_PROMPT")[1].payload["recent_turns"]
    assert {"role": "user", "content": "2.5"} in second  # the answer reaches the parameter prompt


def test_procedure_unavailable_locally(kit: Kit) -> None:
    state, path = run(kit, PROC_Q)
    assert state["status"] == "unavailable" and "UNAVAILABLE_LOCALLY" in state["answer"]
    assert path[-4:] == ["execute_procedure", "respond_failure", "log_turn", "__end__"]


def test_procedure_not_documented_by_the_server(kit: Kit) -> None:
    kit.mcp.script("execute_documented_procedure", procedure("not_documented", message="NOT_DOCUMENTED: no signature"))
    state, path = run(kit, PROC_Q)
    assert path[-4:] == ["execute_procedure", "respond_not_documented", "log_turn", "__end__"]
    assert state["status"] == "not_documented"


def test_procedure_without_documented_signature_is_never_called(kit: Kit) -> None:
    ctx = {**resolve_ok()["context"]}
    ctx["procedures"] = [{**ctx["procedures"][0], "executable": False, "parameters": []}]
    kit.mcp.script("resolve_ontology", resolve_ok(context=ctx))
    state, path = run(kit, PROC_Q)
    assert path[-4:] == ["collect_params", "respond_not_documented", "log_turn", "__end__"]
    assert kit.mcp.calls_to("execute_documented_procedure") == [] and kit.llm.calls_for("PROCEDURE_PARAM_PROMPT") == []
    assert "Ontology gap" in state["answer"] or "executable=false" in state["answer"]


def test_ontology_gap_show_includes_details_block(local_settings) -> None:
    show_kit = make_kit(local_settings.model_copy(update={"IPP_ONTO_GAP_SHOW": True}))
    try:
        ctx = {**resolve_ok()["context"]}
        ctx["procedures"] = [{**ctx["procedures"][0], "executable": False, "parameters": [],
                              "procedure": "dbo.usp_agreement_rebate_admin_fee",
                              "purpose": "Agreement rebate and admin-fee percentages."}]
        show_kit.mcp.script("resolve_ontology", resolve_ok(context=ctx))
        show_kit.llm.script("INTENT_ROUTER_PROMPT", {"intent": "procedure_call", "confidence": 0.95})
        state, _ = run(show_kit, "What are the rebate and admin fee on agreement 0000012345?")
        assert state["status"] == "not_documented"
        blocks = (state.get("answer_payload") or {}).get("blocks") or []
        assert any(b.get("type") == "text" and "Ontology gap details" in (b.get("markdown") or "") for b in blocks)
        assert any("usp_agreement_rebate_admin_fee" in (b.get("markdown") or b.get("message") or "")
                   for b in blocks)
        assert "executable=false" in state["answer"]
    finally:
        cp.close_checkpointers()
        ce.dispose_engines()


def test_procedure_parameter_prompt_failure(kit: Kit) -> None:
    kit.llm.fail_next("PROCEDURE_PARAM_PROMPT", Fail.RATE_LIMIT)
    _, path = run(kit, PROC_Q)
    assert path[-4:] == ["collect_params", "respond_failure", "log_turn", "__end__"]


def test_procedure_strategy_from_a_data_question(kit: Kit) -> None:
    kit.llm.script("INTENT_ROUTER_PROMPT", {"intent": "data_query"})
    _, path = run(kit, PROC_Q)
    assert path[4:6] == ["ground_question", "collect_params"]


# ---------------------------------------------------------------------- describe_object


def test_describe_object_answers_from_the_ontology(kit: Kit) -> None:
    kit.mcp.script("describe_object", describe_ok("ZBGP"))
    state, path = run(kit, "What does ZBGP mean?")
    assert path[3:] == ["intent_router", "describe_object", "log_turn", "__end__"]
    assert "Membership" in state["answer"] and kit.mcp.calls_to("describe_object")[0]["name"] == "ZBGP"
    assert kit.llm.calls_for("SQL_GENERATION_PROMPT") == []


def test_describe_unknown_is_not_documented(kit: Kit) -> None:
    state, path = run(kit, "What does ZBZZ mean?")
    assert path[-3:] == ["respond_not_documented", "log_turn", "__end__"] and state["status"] == "not_documented"


def test_describe_with_unreachable_server(kit: Kit) -> None:
    kit.mcp.script("describe_object", McpError("The data service is not reachable right now."))
    _, path = run(kit, "What does ZBGP mean?")
    assert path[-4:] == ["describe_object", "respond_failure", "log_turn", "__end__"]


# ---------------------------------------------------------------------- exports


def test_export_without_results(kit: Kit) -> None:
    state, path = run(kit, "Export that to PDF")
    assert path[-4:] == ["plan_document", "respond_failure", "log_turn", "__end__"] and "no results" in state["answer"]


def test_export_pdf_sends_stored_rows_and_saves_the_file(kit: Kit) -> None:
    first, _ = run(kit, Q1)
    state, path = run(kit, "Export my results to PDF")
    assert path[-4:] == ["plan_document", "call_pdf_mcp", "log_turn", "__end__"] and state["status"] == "exported"
    (call,) = kit.mcp.calls_to("generate_pdf_report")
    assert call["results"][0]["rows"][0] == ["000000000000100001", 32.12]  # full stored rows, not the preview
    (row,) = kit.rows(ExportFile)
    assert row.request_ids == [first["request_id"]] and row.format == "pdf"
    path_on_disk = kit.settings.resolve(kit.settings.EXPORTS_DIR) / row.rel_path
    assert path_on_disk.read_bytes().startswith(b"%pdf")
    assert kit.workflow.run_turn  # outcome API below
    assert state["files"][-1]["file_id"] == row.file_id


def test_export_both_formats(kit: Kit) -> None:
    run(kit, Q1)
    state, path = run(kit, "Export to PPT and PDF")
    assert path[-5:] == ["plan_document", "call_ppt_mcp", "call_pdf_mcp", "log_turn", "__end__"]
    assert {f["format"] for f in state["files"]} == {"pptx", "pdf"} and state["answer"].count("is ready") == 2


def test_export_pdf_makes_only_a_pdf_even_when_the_model_says_powerpoint(kit: Kit) -> None:
    """Real miss: "export pdf" came back as export_ppt and both files were made."""
    run(kit, Q1)
    kit.llm.script("INTENT_ROUTER_PROMPT", {"intent": "export_ppt", "export_formats": ["pptx", "pdf"],
                                            "confidence": 0.9})
    state, path = run(kit, "export pdf")
    assert [f["format"] for f in state["files"]] == ["pdf"] and "call_ppt_mcp" not in path
    assert kit.llm.calls_for("INTENT_ROUTER_PROMPT")[-1].payload["question"] != "export pdf"  # no model call


def test_model_export_guess_on_a_data_question_is_answered_as_data(kit: Kit) -> None:
    """Real miss: an agreement price question was routed to a PowerPoint export."""
    run(kit, Q1)
    kit.llm.script("INTENT_ROUTER_PROMPT", {"intent": "export_ppt", "export_formats": ["pptx"], "confidence": 0.9})
    state, path = run(kit, Q1)
    assert "plan_document" not in path and state["status"] == "answered"


def test_export_ppt_only(kit: Kit) -> None:
    run(kit, Q1)
    out = kit.ask("Export to PPT")
    assert out.status == "exported" and [f["format"] for f in out.files] == ["pptx"]
    _, path = run(kit, "Export to PPT")
    assert path[-4:] == ["plan_document", "call_ppt_mcp", "log_turn", "__end__"]


@pytest.mark.parametrize("question, tool", [("Export to PPT", "generate_ppt_report"),
                                            ("Export to PDF", "generate_pdf_report")])
def test_report_failure(kit: Kit, question: str, tool: str) -> None:
    run(kit, Q1)
    kit.mcp.script(tool, McpError("section 'x' needs result r-9"))
    state, path = run(kit, question)
    assert path[-3:] == ["respond_failure", "log_turn", "__end__"] and "r-9" in state["answer"]


def test_report_plan_with_unknown_result_is_refused(kit: Kit) -> None:
    run(kit, Q1)
    kit.llm.script("DOCUMENT_PLANNER_PROMPT", {"title": "t", "sections": [{"heading": "h", "kind": "table",
                                                                           "request_id": "invented"}],
                                               "definitions_and_method": [{"request_id": "invented", "question": "q"}]})
    state, _ = run(kit, "Export to PDF")
    assert state["status"] == "failed" and kit.mcp.calls_to("generate_pdf_report") == []


# ---------------------------------------------------------------------- end of session


def test_end_session_writes_the_summary(kit: Kit) -> None:
    run(kit, Q1)
    state, path = run(kit, "end session")
    assert path[3:] == ["intent_router", "summarize_session", "save_summary", "log_turn", "__end__"]
    (summary,) = kit.rows(SessionSummary)
    assert summary.status == "done" and summary.summary_text == state["answer"] and summary.trigger == "end"
    assert summary.covered_through_request_id == kit.rows(ChatSessionLog)[0].request_id


def test_end_session_summary_failure_is_marked(kit: Kit) -> None:
    run(kit, Q1)
    kit.llm.fail_next("SESSION_SUMMARY_PROMPT", Fail.TIMEOUT, times=3)  # every retry fails (SUM-21)
    state, _ = run(kit, "end session")
    (summary,) = kit.rows(SessionSummary)
    assert summary.status == "failed" and summary.attempts == 3 and "pending" in state["answer"]


def test_end_of_empty_session(kit: Kit) -> None:
    state, _ = run(kit, "end session")
    assert "nothing to summarize" in state["answer"] and kit.count(SessionSummary) == 0


# ---------------------------------------------------------------------- conversation follow-ups


def test_explain_previous_uses_stored_turn_not_ontology(kit: Kit) -> None:
    """FU-01 / FU-03: observed-style meta question explains the prior answer with 0 ontology calls."""
    run(kit, Q1)
    before_resolve = len(kit.mcp.calls_to("resolve_ontology"))
    before_describe = len(kit.mcp.calls_to("describe_object"))
    before_backlog = kit.count(OntologyBacklog)
    state, path = run(kit, "can you explain me how you achive the last response")
    assert "resolve_target_turn" in path and "explain_turn" in path
    assert "ground_question" not in path
    assert state["status"] == "answered"
    assert "agreement" in state["answer"].lower() or "object" in state["answer"].lower() or "Explaining" in state["answer"]
    assert len(kit.mcp.calls_to("resolve_ontology")) == before_resolve
    assert len(kit.mcp.calls_to("describe_object")) == before_describe
    assert kit.count(OntologyBacklog) == before_backlog


def test_explain_the_data_skips_intervening_not_documented(kit: Kit) -> None:
    """After a bad describe_object turn, 'explaine the data' still targets the data result."""
    run(kit, Q1)
    kit.llm.script("INTENT_ROUTER_PROMPT", {"intent": "describe_object", "confidence": 0.95})
    run(kit, "what does ZBPR mean?")
    before_resolve = len(kit.mcp.calls_to("resolve_ontology"))
    state, path = run(kit, "can you explaine the data")
    assert "explain_turn" in path and "ground_question" not in path
    assert state["status"] == "answered"
    assert "not documented" not in state["answer"].lower()
    assert "agreement" in state["answer"].lower()
    assert "**Key points**" in state["answer"]  # business explanation, not a technical record dump
    assert len(kit.mcp.calls_to("resolve_ontology")) == before_resolve
    assert (state.get("answer_payload") or {}).get("as_of") or (state.get("grounding_trace") or {}).get("result_ref")


def test_help_answer_skips_ontology_and_backlog(kit: Kit) -> None:
    before_backlog = kit.count(OntologyBacklog)
    state, path = run(kit, "what can you do?")
    assert "help_answer" in path and "ground_question" not in path
    assert state["status"] == "answered" and "Gold Layer" in state["answer"]
    assert kit.count(OntologyBacklog) == before_backlog
    assert kit.mcp.calls_to("resolve_ontology") == []


def test_result_followup_row_count_from_stored_result(kit: Kit) -> None:
    run(kit, Q1)
    before_sql = len(kit.mcp.calls_to("execute_readonly_sql"))
    state, path = run(kit, "how many rows in that table?")
    assert "result_followup" in path and state["status"] == "answered"
    assert state["answer"] == "Your previous answer has **3** rows."
    assert len(kit.mcp.calls_to("execute_readonly_sql")) == before_sql


def test_breakdown_after_an_answer_runs_a_new_query(kit: Kit) -> None:
    """Observed: 'each class of trades having how many products listed insied it' after a 5-row answer replied
    'From your previous result: 5 row(s) stored.' It asks for a grouped count, so it needs a new query."""
    run(kit, Q1)
    before_sql = len(kit.mcp.calls_to("execute_readonly_sql"))
    kit.llm.script("INTENT_ROUTER_PROMPT", {"intent": "result_followup", "target_ref": "T-1", "confidence": 0.95})
    state, path = run(kit, "each class of trades having how many products listed insied it like C1 have 100 products")
    assert "ground_question" in path and len(kit.mcp.calls_to("execute_readonly_sql")) > before_sql
    assert "previous result" not in (state.get("answer") or "").lower()


def test_unrecognised_table_question_is_answered_fresh(kit: Kit) -> None:
    run(kit, Q1)
    kit.llm.script("INTENT_ROUTER_PROMPT", {"intent": "result_followup", "target_ref": "T-1", "confidence": 0.95})
    _, path = run(kit, "what about the products in that table")
    assert "result_followup" in path and "ground_question" in path


def test_result_followup_escalates_when_new_metric_missing_from_columns(kit: Kit) -> None:
    """Price-impact table cannot answer rebate → hand off to a new data_query / SQL path."""
    run(kit, Q1)
    before_sql = len(kit.mcp.calls_to("execute_readonly_sql"))
    # Force result_followup even though fast-path now skips rebate (covers LLM mis-route).
    kit.llm.script("INTENT_ROUTER_PROMPT",
                   {"intent": "result_followup", "target_ref": "T-1", "confidence": 0.95})
    state, path = run(kit, "any rebate given in this agreement 0000012345")
    assert "result_followup" in path and "ground_question" in path
    assert state["status"] == "answered"
    assert "From your previous result" not in (state.get("answer") or "")
    assert len(kit.mcp.calls_to("execute_readonly_sql")) > before_sql


def test_result_followup_top_n_returns_n_rows(kit: Kit) -> None:
    run(kit, Q1)
    state, path = run(kit, "give me top 5 Product Description")
    assert "result_followup" in path and state["status"] == "answered"
    assert "top **3**" in state["answer"] or "top **5**" in state["answer"]
    # Fake MCP has 3 product rows — ask for 5, get all 3 ranked.
    assert state["answer"].count("\n1. ") + state["answer"].count("\n2. ") >= 1
    assert "1." in state["answer"] and "2." in state["answer"] and "3." in state["answer"]
    assert "AGREEMENT_PROD_NUM" in state["answer"] or "PROD" in state["answer"].upper()


def test_rank_ask_with_nothing_to_rank_by_runs_a_new_query(kit: Kit) -> None:
    """Real miss: "top 5 agreements having more business impact" over a list of agreement names stopped
    with "Cannot extract from the previous result"; the earlier table cannot answer it, so ask the data."""
    import json

    run(kit, Q1)
    (log,) = kit.rows(ChatSessionLog)
    path = kit.settings.resolve(kit.settings.RESULTS_DIR) / SESSION / f"{log.request_id}.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["columns"] = ["CUSTOMER_NUM", "CUSTOMER_NAME1", "CUSTOMER_NAME2"]
    data["rows"] = [["0000100002", "Johnson Clinic", None], ["0000100012", "Wagner Clinic", None]]
    data["row_count"] = 2
    path.write_text(json.dumps(data), encoding="utf-8")
    before_backlog = kit.count(OntologyBacklog)
    state, node_path = run(kit, "which customer order most")
    i = node_path.index("result_followup")
    assert node_path[i + 1] == "ground_question" and "execute_sql" in node_path
    assert state["status"] == "answered" and "Cannot extract" not in (state["answer"] or "")
    assert kit.count(OntologyBacklog) == before_backlog  # not a documentation gap: nothing logged


def test_follow_up_on_an_expired_table_runs_a_new_query(kit: Kit) -> None:
    run(kit, Q1)
    (log,) = kit.rows(ChatSessionLog)
    (kit.settings.resolve(kit.settings.RESULTS_DIR) / SESSION / f"{log.request_id}.json").unlink()
    state, node_path = run(kit, "show me the top 3 by price from that result")
    assert node_path[node_path.index("result_followup") + 1] == "ground_question"
    assert state["status"] == "answered" and "no longer available" not in (state["answer"] or "")


def test_refine_previous_rewrites_into_data_path(kit: Kit) -> None:
    run(kit, Q1)
    state, path = run(kit, "same for last quarter")
    assert "rewrite_standalone" in path and "ground_question" in path
    assert state["status"] == "answered"
    assert state.get("rewritten_question") or "Additional instruction" in (state.get("question") or "")


def test_explain_with_no_prior_turn_goes_to_log(kit: Kit) -> None:
    state, path = run(kit, "can you explain me how you achive the last response")
    assert path[-3:] == ["resolve_target_turn", "log_turn", "__end__"]
    assert "no earlier answer" in state["answer"].lower()


def test_result_followup_truncated_aggregate_requeries(kit: Kit) -> None:
    import json

    run(kit, Q1)
    (log,) = kit.rows(ChatSessionLog)
    assert log.result_ref
    path = kit.settings.resolve(kit.settings.RESULTS_DIR) / SESSION / f"{log.request_id}.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["truncated"] = True
    path.write_text(json.dumps(data), encoding="utf-8")
    state, node_path = run(kit, "what's the total in that table?")
    assert "result_followup" in node_path and "ground_question" in node_path
    assert state["status"] == "answered"


# ---------------------------------------------------------------------- business follow-ups (pricing analyst voice)
TECHNICAL = ("dbo.", "fact_agreement_item", "AGREEMENT_DERIVED_EA_AMOUNT", "CONDITION_TYPE", "SELECT ")


def test_explain_is_business_language_without_technical_terms(kit: Kit) -> None:
    run(kit, Q1)
    state, path = run(kit, "give me the key points in simple terms")
    assert "explain_turn" in path and "ground_question" not in path
    text = state["answer"]
    assert "**Key points**" in text and "**How I worked it out**" in text
    assert not [t for t in TECHNICAL if t in text], text
    assert "under **Details**" in text  # technical detail is one click away, not in the explanation
    (call,) = kit.llm.calls_for("EXPLAIN_TURN_PROMPT")
    assert call.payload["facts"] and call.payload["rows_preview"]  # the model words facts from the record


def test_explain_shows_sql_only_when_asked(kit: Kit) -> None:
    run(kit, Q1)
    state, _ = run(kit, "show me the sql")
    assert "**Technical details**" in state["answer"] and "```sql" in state["answer"]


def test_explain_rejects_invented_numbers_and_falls_back(kit: Kit) -> None:
    run(kit, Q1)
    invented = {"headline": "Prices rose 47.3% last year.", "key_points": ["Average price is 999.99."],
                "how_it_was_worked_out": [], "keep_in_mind": [], "next_questions": []}
    kit.llm.script("EXPLAIN_TURN_PROMPT", invented, invented)  # first try and the retry both invent numbers
    state, _ = run(kit, "give me the key points")
    assert "47.3" not in state["answer"] and "999.99" not in state["answer"]
    assert "**Key points**" in state["answer"] and len(kit.llm.calls_for("EXPLAIN_TURN_PROMPT")) == 2


def test_draft_email_over_the_previous_answer(kit: Kit) -> None:
    run(kit, Q1)
    before_backlog = kit.count(OntologyBacklog)
    before_sql = len(kit.mcp.calls_to("execute_readonly_sql"))
    state, path = run(kit, "draft an email to the sales team about this")
    assert path[-4:] == ["resolve_target_turn", "draft_email", "log_turn", "__end__"]
    blocks = state["answer_payload"]["blocks"]
    email = next(b for b in blocks if b["type"] == "email")
    assert email["subject"] and email["body_text"].startswith("Hi team,")
    assert email["body_text"].rstrip().endswith("[Your name]") and "**Subject:**" in email["markdown"]
    assert not [t for t in TECHNICAL if t in email["body_text"]]
    assert kit.count(OntologyBacklog) == before_backlog
    assert len(kit.mcp.calls_to("execute_readonly_sql")) == before_sql  # drafted from the stored turn
    (call,) = kit.llm.calls_for("DRAFT_EMAIL_PROMPT")
    assert call.payload["question"] == Q1 and "sales team" in call.payload["request"]


def test_draft_email_without_the_model_uses_a_template(kit: Kit) -> None:
    run(kit, Q1)
    kit.llm.fail_next("DRAFT_EMAIL_PROMPT", Fail.TIMEOUT)
    state, _ = run(kit, "write an email about the last result")
    email = next(b for b in state["answer_payload"]["blocks"] if b["type"] == "email")
    assert state["status"] == "answered" and "test environment" in email["body_text"]  # local data caveat


def test_draft_email_with_no_earlier_answer(kit: Kit) -> None:
    state, path = run(kit, "draft an email about this")
    assert path[-3:] == ["resolve_target_turn", "log_turn", "__end__"]
    assert "no earlier answer" in state["answer"].lower()


# ---------------------------------------------------------------------- first question is never a follow-up


def test_first_question_with_how_many_is_a_data_question(kit: Kit) -> None:
    """Observed: 'how many contacts are exparing in this quater' as the first message answered
    'There's no earlier answer in this session yet'."""
    kit.llm.script("INTENT_ROUTER_PROMPT", {"intent": "result_followup", "target_ref": "T-1", "confidence": 0.9})
    state, path = run(kit, "how many contacts are exparing in this quater")
    assert "resolve_target_turn" not in path and "ground_question" in path
    assert state["intent"] == "data_query" and "no earlier answer" not in (state["answer"] or "").lower()


def test_how_many_after_an_answer_still_works_on_that_table(kit: Kit) -> None:
    run(kit, Q1)
    _, path = run(kit, "how many rows are in that table")
    assert "result_followup" in path


# ---------------------------------------------------------------------- long tables -> every row in Excel

LONG = [[f"0000000000001{i:05d}", 10.0 + i] for i in range(25)]


def test_long_answer_shows_ten_rows_then_offers_excel(kit: Kit) -> None:
    kit.mcp.script("execute_readonly_sql", query_ok(LONG))
    state, _ = run(kit, Q1)
    blocks = state["answer_payload"]["blocks"]
    assert [b["type"] for b in blocks][:2] == ["text", "table"]  # business words first, then the data
    table = blocks[1]
    assert table["row_count_shown"] == 10 and table["total_rows"] == 25
    (offer,) = [b for b in blocks if b.get("code") == "MORE_ROWS"]
    assert offer["message"].endswith("Would you like all 25 rows in Excel?")
    assert state["answer"].endswith("in Excel?")  # kept in the chat history for the "yes"


def test_yes_to_the_offer_sends_every_row_as_excel(kit: Kit) -> None:
    kit.mcp.script("execute_readonly_sql", query_ok(LONG))
    first, _ = run(kit, Q1)
    routed = len(kit.llm.calls_for("INTENT_ROUTER_PROMPT"))
    ran = len(kit.mcp.calls_to("execute_readonly_sql"))
    state, path = run(kit, "yes please")
    assert path[-4:] == ["resolve_target_turn", "full_results", "log_turn", "__end__"]
    (file,) = [b for b in state["answer_payload"]["blocks"] if b["type"] == "file"]
    rid = first["request_id"]
    assert file["source"] == "result" and file["format"] == "xlsx" and file["row_count"] == 25
    assert file["download_url"].endswith(f"/results/{rid}/download?format=xlsx")
    assert state["answer"].startswith("Here are all 25 rows")
    assert len(kit.llm.calls_for("INTENT_ROUTER_PROMPT")) == routed  # a plain yes needs no model call
    assert len(kit.mcp.calls_to("execute_readonly_sql")) == ran  # nothing is re-run


def test_asking_for_all_the_data_in_excel_works_without_an_offer(kit: Kit) -> None:
    run(kit, Q1)
    state, path = run(kit, "give me all the data in excel")
    assert path[-3:] == ["full_results", "log_turn", "__end__"]
    (file,) = [b for b in state["answer_payload"]["blocks"] if b["type"] == "file"]
    assert file["row_count"] == 3


def test_yes_without_an_offer_is_not_an_excel_request(kit: Kit) -> None:
    run(kit, Q1)  # 3 rows: everything is already on screen, nothing was offered
    _, path = run(kit, "yes")
    assert "full_results" not in path


def test_excel_request_with_no_earlier_table(kit: Kit) -> None:
    state, path = run(kit, "send me all the rows in excel")
    assert path[-3:] == ["resolve_target_turn", "log_turn", "__end__"]
    assert "full_results" not in path and state["status"] == "answered"


# ---------------------------------------------------------------------- coverage (exit criterion)


def test_every_graph_edge_is_taken(local_settings) -> None:
    """Runs last in this module: the scenarios above must have crossed every edge of the graph."""
    k = make_kit(local_settings)
    try:
        edges = {(e.source, e.target) for e in k.workflow.graph.get_graph().edges}
    finally:
        cp.close_checkpointers()
        ce.dispose_engines()
    missing = edges - EDGES_TAKEN
    if not EDGES_TAKEN:
        pytest.skip("run with the whole module to measure edge coverage")
    assert not missing, f"edges no scenario takes: {sorted(missing)}"


# ---------------------------------------------------------------------- stop
def test_stop_discards_the_turn_and_the_next_question_starts_clean(kit: Kit) -> None:
    out = kit.workflow.run_turn(SESSION, USER, "a question the user stops", should_stop=lambda: True)
    assert out.status == "cancelled" and out.answer is None
    state = kit.state()
    assert not [m for m in state["messages"] if "stops" in str(m.content)]  # gone from the history
    assert kit.count(ChatSessionLog) == 0  # never logged as a turn
    after = kit.ask(Q1)
    assert after.status == "answered"
    assert [m.content for m in kit.state()["messages"] if m.id.endswith(":q")] == [Q1]


def test_stop_after_the_answer_is_ready_lets_the_turn_finish(kit: Kit) -> None:
    seen: list[str] = []
    out = kit.workflow.run_turn(SESSION, USER, Q1, on_step=seen.append,
                                should_stop=lambda: "format_answer" in seen)
    assert out.status == "answered" and seen[-1] == "log_turn" and kit.count(ChatSessionLog) == 1
