"""External .md prompt packs + LangChain ChatPromptTemplate loading."""
from __future__ import annotations

import pytest
from langchain_core.prompts import ChatPromptTemplate

from nl2sql_api.graph.followup_routing import (
    accepts_full_results_offer,
    check_export_decision,
    clear_export_request,
    suggest_followup,
)
from nl2sql_api.graph.nodes import result_problems
from nl2sql_api.prompts.md_loader import build_chat_prompt_template, list_pack_files
from nl2sql_api.prompts.prompt_registry import PROMPTS, get_prompt

from tests.support.prompt_samples import payload


def test_all_registered_prompts_have_md_packs() -> None:
    files = {p.stem for p in list_pack_files()}
    assert set(PROMPTS) <= files
    assert get_prompt("INTENT_ROUTER_PROMPT").version == "2.6"  # 2.6: full_results (all rows in Excel)
    assert get_prompt("INTENT_ROUTER_PROMPT").source_path is not None


def test_chat_prompt_template_from_pack() -> None:
    spec = get_prompt("INTENT_ROUTER_PROMPT")
    assert isinstance(spec.chat_prompt, ChatPromptTemplate)
    rebuilt = build_chat_prompt_template(spec.system, spec.user)
    assert isinstance(rebuilt, ChatPromptTemplate)
    messages = spec.format_messages(payload("INTENT_ROUTER_PROMPT"))
    assert messages[0].type == "system" and "explain_previous" in str(messages[0].content)
    assert "<question>" in str(messages[1].content)


def test_fu01_fast_path_observed_message() -> None:
    hint = suggest_followup("can you explain me how you achive the last response")
    assert hint is not None
    assert hint["intent"] == "explain_previous"
    assert hint["target_ref"] == "T-1"


def test_fu01_fast_path_explain_the_data_typo() -> None:
    """Session fdc3a43c: 'explaine the data' must not fall through to describe_object."""
    from nl2sql_api.graph.followup_routing import merge_router_decision

    hint = suggest_followup("can you explaine the data")
    assert hint is not None and hint["intent"] == "explain_previous"
    decided = merge_router_decision(
        llm_intent="describe_object", llm_target_ref=None, llm_focus=None,
        llm_confidence=0.92, llm_reason="asks what data means", hint=hint)
    assert decided["intent"] == "explain_previous"
    conf = suggest_followup("can you explain how much you confident on the above")
    assert conf is not None and conf["intent"] == "explain_previous"
    assert conf["focus"] == "corrections"


def test_fu_result_followup_customer_order_most() -> None:
    assert suggest_followup("which customer order most")["intent"] == "result_followup"
    assert suggest_followup("howmany customer in this contract ??")["intent"] == "result_followup"
    # New metric on same agreement must NOT be forced into result_followup.
    assert suggest_followup("any rebate given in this agreement 0000012345") is None
    assert suggest_followup("give me top 5 Product Description")["intent"] == "result_followup"


@pytest.mark.parametrize("question", ["draft an email to the sales team about this",
                                      "Write a mail summarising the last result", "email this to my manager",
                                      "turn that into an email"])
def test_fast_path_draft_email(question: str) -> None:
    assert suggest_followup(question)["intent"] == "draft_email"


@pytest.mark.parametrize("question", ["give me the key points", "explain in simple terms",
                                      "what does this mean for pricing", "summarise that answer"])
def test_fast_path_key_points_is_a_business_explanation(question: str) -> None:
    hint = suggest_followup(question)
    assert hint["intent"] == "explain_previous" and hint["focus"] == "all"


@pytest.mark.parametrize("question", ["show me email addresses of customers",
                                      "What is the agreement price for each product on agreement 0000012345?"])
def test_fast_path_leaves_data_questions_alone(question: str) -> None:
    assert suggest_followup(question) is None


@pytest.mark.parametrize("question", ["give me all the data in excel", "Download the full list",
                                      "send me all 250 rows in a spreadsheet", "export this to excel",
                                      "I need the complete table as an Excel file"])
def test_fast_path_full_results(question: str) -> None:
    assert suggest_followup(question)["intent"] == "full_results"


OFFER = "This result has 250 rows and the chat shows the first 10. Would you like all 250 rows in Excel?"


@pytest.mark.parametrize("reply", ["yes", "Yes please", "ok", "sure, send it", "go ahead!", "yes please in excel"])
def test_a_plain_yes_accepts_the_excel_offer(reply: str) -> None:
    assert accepts_full_results_offer(reply, f"Prices are below.\n\n{OFFER}")


@pytest.mark.parametrize("reply,last", [("yes", "Prices are below."), ("yes", None),
                                        ("yes, but only for 2025", OFFER), ("no thanks", OFFER)])
def test_yes_only_counts_right_after_the_offer(reply: str, last: str | None) -> None:
    assert not accepts_full_results_offer(reply, last)


@pytest.mark.parametrize("question", ["how many contacts are exparing in this quater",
                                      "How many contracts are expiring this quarter?",
                                      "which agreements expire next month", "contracts up for renewal in Q1"])
def test_expiry_questions_are_new_data_questions(question: str) -> None:
    assert suggest_followup(question) is None  # never "an op on the previous table"


@pytest.mark.parametrize("question", ["each class of trades having how many products listed insied it",
                                      "how many products per franchise", "how many customers in every region",
                                      "count of agreements by class of trade"])
def test_breakdowns_are_new_data_questions(question: str) -> None:
    assert suggest_followup(question) is None  # a grouped count, not the previous table's row count


@pytest.mark.parametrize("question", ["how many rows in that table?", "sort by price", "top 5 in that table"])
def test_plain_table_ops_stay_follow_ups(question: str) -> None:
    assert suggest_followup(question)["intent"] == "result_followup"


# ---------------------------------------------------------------------- export formats follow the user's words
@pytest.mark.parametrize("question, formats", [
    ("export pdf", ["pdf"]),
    ("Export the session results to PDF", ["pdf"]),
    ("give me this as slides", ["pptx"]),
    ("Export to PPT and PDF", ["pptx", "pdf"]),
    ("powerpoint please", ["pptx"]),
])
def test_clear_export_requests_name_their_formats(question: str, formats: list[str]) -> None:
    assert clear_export_request(question) == formats


@pytest.mark.parametrize("question", [
    "What is the agreement price for each product on agreement 0000012345?",
    "how many products are listed in each class of trade",
    "export the report",  # no format named: the model may pick one, see check_export_decision
])
def test_no_format_named_is_not_a_clear_export(question: str) -> None:
    assert clear_export_request(question) == []


def test_named_formats_override_the_model() -> None:
    assert check_export_decision("export pdf", "export_ppt", ["pptx", "pdf"]) == ("export_pdf", ["pdf"])


def test_an_unnamed_export_makes_one_file_not_two() -> None:
    assert check_export_decision("export the report", "export_ppt", ["pptx", "pdf"]) == ("export_ppt", ["pptx"])


def test_export_guess_without_any_export_words_is_a_data_question() -> None:
    q = "What is the agreement price for each product on agreement 0000012345?"
    assert check_export_decision(q, "export_ppt", ["pptx"]) == ("data_query", [])


def test_non_export_intents_carry_no_formats() -> None:
    assert check_export_decision("explain that", "explain_previous", ["pdf"]) == ("explain_previous", [])


# ---------------------------------------------------------------------- result shape checks
def test_one_column_of_repeats_is_flagged() -> None:
    rows = [["C2"], ["C4"], ["C4"], ["C1"], ["C2"], ["C4"]]
    (problem,) = result_problems("what classes of trade are there", "SELECT m.C FROM t AS m", ["C"], rows, 6)
    assert "repeats the same 3 values across 6 rows" in problem[0] and "distinct" in problem[1]


def test_distinct_values_pass() -> None:
    rows = [["C1"], ["C2"], ["C3"], ["C4"], ["C5"]]
    assert result_problems("what classes of trade are there", "SELECT DISTINCT m.C FROM t AS m", ["C"], rows, 5) == []


def test_a_filled_self_imposed_top_is_flagged() -> None:
    sql = "SELECT TOP 500 i.P, i.A FROM dbo.f AS i"
    (problem,) = result_problems("list every product with its price", sql, ["P", "A"], [["p", 1]] * 3, 500)
    assert "own limit of 500 rows" in problem[0]


@pytest.mark.parametrize("question, sql, rows", [
    ("which product has the highest price", "SELECT TOP 1 i.P, i.A FROM dbo.f AS i", 1),  # superlative
    ("show the top 100 products by sales", "SELECT TOP 100 i.P, i.A FROM dbo.f AS i", 100),  # asked for
    ("list every product with its price", "SELECT TOP 500 i.P, i.A FROM dbo.f AS i", 25),  # not reached
])
def test_limits_that_fit_the_question_pass(question: str, sql: str, rows: int) -> None:
    assert result_problems(question, sql, ["P", "A"], [["p", 1]] * 3, rows) == []
