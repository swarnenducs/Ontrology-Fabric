"""API payloads -> chat messages, details tabs, history labels and the context meter (plan_ui.md §5, §6)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from nl2sql_ui import formatting as fmt

pytestmark = [pytest.mark.env_local, pytest.mark.gate_pr]
NOW = datetime(2026, 12, 3, 15, 0, tzinfo=timezone.utc)


def test_status_pills_mark_api_and_mcp() -> None:
    ok = fmt.status_pills(api_ok=True, mcp_ok=True)
    assert "API connected" in ok and "MCP available" in ok and "status-ok" in ok
    bad = fmt.status_pills(api_ok=False, mcp_ok=False)
    assert "status-bad" in bad and "status-ok" not in bad


def test_progress_message_is_collapsible_and_marks_steps() -> None:
    running = fmt.progress_message(["Reading", "Grounding"], done=False)
    assert running["metadata"] == {"title": "Working…", "status": "pending"}
    assert running["content"] == "✓ Reading\n… Grounding"
    done = fmt.progress_message(["Reading", "Grounding"], done=True,
                                api_hits=["POST /v1/sessions/x/messages  → 200 · 12 ms"])
    assert done["metadata"]["status"] == "done"
    assert "**API hits**" in done["content"] and "POST /v1/sessions/x/messages" in done["content"]
    assert fmt.api_activity_markdown(base_url="http://127.0.0.1:8000", hits=["GET /health → 200"],
                                     connected=True).startswith("**API:**")


@pytest.mark.parametrize("event, data, expected", [
    ("answer", {"answer": "3 products.", "files": []}, "3 products."),
    ("answer", {"answer": "Ready.", "files": [{"file_id": "x"}]}, "Downloads"),
    ("clarification", {"question": {"question": "Which price?", "options": ["a", "b"]}}, "Choose one of the options"),
    ("not_documented", {"message": "NOT_DOCUMENTED: churn rate"}, "isn't documented in the Gold Layer ontology: churn"),
    ("error", {"message": "UNAVAILABLE_LOCALLY: needs Fabric"}, "Available only in the Azure environment"),
    ("error", {"message": "The data service is down."}, "Try rephrasing"),
])
def test_terminal_messages(event: str, data: dict, expected: str) -> None:
    msg = fmt.terminal_message(event, data)
    assert msg["role"] == "assistant" and expected in msg["content"]


def test_not_documented_has_no_prefix_and_says_it_was_logged() -> None:
    msg = fmt.terminal_message("not_documented", {"message": "NOT_DOCUMENTED: churn rate"})
    assert "NOT_DOCUMENTED:" not in msg["content"] and "logged for the data team" in msg["content"]


def test_trace_markdown() -> None:
    md = fmt.trace_markdown({"objects": ["dbo.fact_agreement_item"], "metrics": ["m"], "formulas": ["SUM(x)"],
                             "filters": ["CONDITION_TYPE = 'ZBPR'"], "as_of": "2026-10-19", "row_count": 3,
                             "truncated": True, "data_mode": "local_mirror"}, "local")
    for part in ("`dbo.fact_agreement_item`", "SUM(x)", "ZBPR", "as of **2026-10-19**", "3 row(s)", "row cap reached",
                 "local mirror (synthetic)", "environment: LOCAL"):
        assert part in md
    assert fmt.trace_markdown(None, "local").startswith("_No grounding trace")


def test_calls_markdown() -> None:
    md = fmt.calls_markdown(
        [{"seq": 1, "kind": "llm", "name": "INTENT_ROUTER_PROMPT", "duration_ms": 120, "status": "ok"},
         {"seq": 2, "kind": "mcp", "name": "resolve_ontology", "duration_ms": 40, "status": "error",
          "error": "McpError"}],
        latency_ms=500)
    assert "Turn latency: **500** ms" in md
    assert "`INTENT_ROUTER_PROMPT`" in md and "LLM" in md and "MCP" in md
    assert "error (McpError)" in md
    assert fmt.calls_markdown(None).startswith("_No underlying API calls")


def test_request_log_json_and_with_request_id() -> None:
    doc = {"request_id": "abcd1234deadbeef", "api": [
        {"endpoint": "llm/INTENT_ROUTER_PROMPT", "logs": {"seq": 1, "duration_ms": 10, "status": "ok"}}]}
    text = fmt.request_log_json(doc)
    assert '"request_id": "abcd1234deadbeef"' in text and "llm/INTENT_ROUTER_PROMPT" in text
    user = {"role": "user", "content": "Hello"}
    assert fmt.with_request_id(user, "abcd1234deadbeef") == user  # user bubbles stay clean
    msg = fmt.with_request_id({"role": "assistant", "content": "Done."}, "abcd1234deadbeef")
    assert msg["content"].startswith("Done.") and "title" not in msg.get("metadata", {})
    assert "<span class='req-tag' title='abcd1234deadbeef'>req abcd1234</span>" in msg["content"]
    assert fmt.request_choices({"1": "rid1", "2": "rid1", "3": "rid2"})[0][1] == "rid2"


def test_merge_request_log_url_hit_and_ui_respond() -> None:
    merged = fmt.merge_request_log(
        request_id="r1",
        server_log={"request_id": "r1", "api": [{"endpoint": "llm/X", "logs": {"seq": 1}}], "latency_ms": 9},
        url_hits=[{"endpoint": "POST /v1/sessions/s/messages", "logs": {"kind": "url_hit", "status": 200}}],
        ui_respond={"event": "answer", "status": "answered", "chars": 12},
        env="Local",
    )
    assert merged["env"] == "Local" and merged["api"][0]["endpoint"].startswith("POST ")
    assert merged["api"][1]["endpoint"] == "llm/X"
    assert merged["api"][2]["endpoint"] == "ui/respond"
    assert "ui_respond" in fmt.request_log_json(merged)


def test_merge_request_log_keeps_failure_fields() -> None:
    merged = fmt.merge_request_log(
        request_id="eb0fae7d",
        server_log={
            "request_id": "eb0fae7d",
            "status": "failed",
            "answer": "chart 'Agreement Prices Chart': x column 'Product Number' is not in result",
            "api": [{"endpoint": "turn/outcome", "logs": {"kind": "outcome", "status": "failed",
                                                          "message": "chart …"}}],
        },
        url_hits=[],
        ui_respond={"event": "error", "status": "failed", "message": "chart …", "chars": 40},
        env="Local",
    )
    assert merged["status"] == "failed"
    assert "Product Number" in merged["answer"]
    assert any(e["endpoint"] == "turn/outcome" for e in merged["api"])
    assert any(e["endpoint"] == "ui/respond" for e in merged["api"])


def test_results_note() -> None:
    assert fmt.results_note({"shown": 3, "row_count": 3}) == "Showing 3 of 3 row(s)."
    assert "row cap" in fmt.results_note({"shown": 500, "row_count": 500, "truncated": True})


def test_history_groups_and_labels() -> None:
    items = [{"session_id": "a", "title": "Revenue by agreement", "last_activity_at": NOW.isoformat(),
              "summary_label": "final"},
             {"session_id": "b", "title": "x" * 80, "last_activity_at": (NOW - timedelta(days=3)).isoformat(),
              "summary_label": "pending"},
             {"session_id": "c", "title": None, "last_activity_at": (NOW - timedelta(days=30)).isoformat(),
              "summary_label": "provisional"}]
    choices = fmt.history_choices(items, NOW)
    assert choices[0] == ("Today · Revenue by agreement ✓", "a")
    assert choices[1][0].startswith("This week · xxx") and choices[1][0].endswith("… ○")
    assert choices[2] == ("Older · Untitled session ◐", "c")


def test_session_card() -> None:
    md = fmt.session_card({"title": "T", "summary_label": "final", "turns": 2, "summary_text": "Looked at prices.",
                           "objects_used": ["dbo.fact_agreement_item"],
                           "files": [{"format": "pdf", "file_id": "12345678-aaaa"}]})
    assert "Final summary · 2 turn(s)" in md and "Looked at prices." in md
    assert "`dbo.fact_agreement_item`" in md and "PDF (12345678)" in md


def test_thread_messages_for_resume() -> None:
    out = fmt.thread_messages({"running_summary": "Earlier: prices.", "messages": [
        {"id": "r1:q", "role": "user", "text": "Q", "request_id": "r1"},
        {"id": "r1:a", "role": "assistant", "text": "A", "request_id": "r1"}]})
    assert out[0]["metadata"]["title"].startswith("Earlier") and out[1:] == [
        {"role": "user", "content": "Q"}, {"role": "assistant", "content": "A"}]


def test_context_meter() -> None:
    assert fmt.context_meter(None) == "Context: no session yet"
    text = fmt.context_meter({"context_tokens": 4000, "budget_tokens": 16000, "compaction_count": 2})
    assert "25%" in text and "4,000 / 16,000 tokens" in text and "2 compaction(s)" in text


def test_quick_replies_only_for_the_excel_offer() -> None:
    offer = {"blocks": [{"type": "table", "total_rows": 250},
                        {"type": "notice", "code": "MORE_ROWS", "message": "… Would you like all 250 rows in Excel?"}]}
    assert fmt.quick_replies(offer) == [{"label": "Yes, all 250 rows in Excel", "text": "yes"}]
    assert fmt.quick_replies({"blocks": [{"type": "table", "total_rows": 3}]}) == []
    assert fmt.quick_replies(None) == []
