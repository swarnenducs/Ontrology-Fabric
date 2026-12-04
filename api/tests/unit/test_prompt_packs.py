"""External .md prompt packs + LangChain ChatPromptTemplate loading."""
from __future__ import annotations

from langchain_core.prompts import ChatPromptTemplate

from nl2sql_api.graph.followup_routing import suggest_followup
from nl2sql_api.prompts.md_loader import build_chat_prompt_template, list_pack_files
from nl2sql_api.prompts.prompt_registry import PROMPTS, get_prompt

from tests.support.prompt_samples import payload


def test_all_registered_prompts_have_md_packs() -> None:
    files = {p.stem for p in list_pack_files()}
    assert set(PROMPTS) <= files
    assert get_prompt("INTENT_ROUTER_PROMPT").version == "2.4"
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
