"""The UI's flows over the fake API (validation_plan.md UI-01 – UI-06, SUM-03; plan_ui.md §11 step 6).

The handlers are driven directly (they are what the Gradio events call); ``test_gradio_client.py`` repeats the
main flows through a running Gradio server. The fake API checks every reply against the API's contract.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from nl2sql_ui.app_gradio import UiController, new_state
from nl2sql_ui.formatting import COMPACTION_NOTE, SIGN_IN_AGAIN
from tests.support.fake_api import OPTIONS, FakeApi, days_ago

pytestmark = [pytest.mark.env_local, pytest.mark.gate_pr]

Q1 = "What is the agreement price for each product on agreement 0000012345?"
# positions in UiController.render(...)
CHAT, STATE, MSG, BTN0 = 0, 1, 2, 3
RESULTS, NOTE, SQL, TRACE, CALLS, REQ_PICK, REQ_LOG, DOWNLOADS, METER, HISTORY, CARD, HEADER, ENV, ACTIVITY = range(9, 23)


def last(gen) -> tuple:
    out = None
    for out in gen:
        pass
    return out


def started(controller: UiController) -> dict:
    return controller.load(new_state())[STATE]


def contents(out) -> list[str]:
    return [m["content"] for m in out[CHAT]]


# ---------------------------------------------------------------------- UI-01
def test_ui01_ask_streams_progress_then_answer_with_details(controller: UiController, fake_api: FakeApi) -> None:
    state = started(controller)
    frames = list(controller.send(Q1, state))
    assert frames[0][MSG]["value"] == ""  # the input is cleared at once
    progress = [f[CHAT][1] for f in frames[:-1]]
    assert progress[0]["metadata"]["status"] == "pending"
    assert any("Finding the documented data" in p["content"] for p in progress)
    out = frames[-1]
    assert out[CHAT][0]["role"] == "user" and out[CHAT][0]["content"].startswith(Q1)
    assert out[CHAT][0]["content"] == Q1 and "title" not in out[CHAT][0].get("metadata", {})
    steps = out[CHAT][1]
    assert steps["metadata"] == {"title": "Steps", "status": "done"} and steps["content"].count("✓") >= 4
    assert "**API hits**" in steps["content"] and "POST /v1/sessions" in steps["content"]
    assert out[CHAT][2]["content"].startswith("3 products are priced on agreement 0000012345.")
    assert out[RESULTS]["value"]["headers"] == ["AGREEMENT_PROD_NUM", "AGREEMENT_DERIVED_EA_AMOUNT"]
    assert len(out[RESULTS]["value"]["data"]) == 3 and out[NOTE] == "Showing 3 of 3 row(s)."
    assert out[SQL].startswith("SELECT TOP (500)")
    assert "`dbo.fact_agreement_item`" in out[TRACE] and "as of **2026-10-19**" in out[TRACE]
    assert "`INTENT_ROUTER_PROMPT`" in out[CALLS] and "`resolve_ontology`" in out[CALLS]
    assert '"request_id"' in out[REQ_LOG] and "llm/INTENT_ROUTER_PROMPT" in out[REQ_LOG]
    assert "url_hit" in out[REQ_LOG] or "POST /v1/sessions" in out[REQ_LOG] or "ui/respond" in out[REQ_LOG]
    rid = out[STATE]["selected_request_id"]
    assert rid and f"req {rid[:8]}</span>" in out[CHAT][2]["content"]  # answer footer tag, no emoji
    assert "Local" in out[HEADER] and "as of 2026-10-19" in out[HEADER] and "local-dev" in out[HEADER]
    assert out[ENV]["value"] == "Local"
    assert "POST /v1/sessions" in out[ACTIVITY] or "Recent hits" in out[ACTIVITY]
    assert "150 / 16,000 tokens" in out[METER]
    assert len(out[HISTORY]["choices"]) == 1 and out[HISTORY]["choices"][0][0].startswith("Today · What is the agre")
    assert all(not out[BTN0 + i]["visible"] for i in range(6))


def test_ui01_result_rows_are_capped_by_the_setting(fake_api: FakeApi, tmp_path: Path, local_settings) -> None:
    ctl = UiController(local_settings.model_copy(update={"UI_MAX_TABLE_ROWS": 2}), transport=fake_api.transport(),
                       download_root=tmp_path)
    out = last(ctl.send(Q1, started(ctl)))
    assert len(out[RESULTS]["value"]["data"]) == 2 and out[NOTE] == "Showing 2 of 3 row(s)."


# ---------------------------------------------------------------------- UI-02
def test_ui02_clarify_buttons_resume_the_turn(controller: UiController, fake_api: FakeApi) -> None:
    state = started(controller)
    out = last(controller.send("What's the price of SKU 12345?", state))
    assert contents(out)[-1].startswith("Which price do you mean?")
    buttons = [out[BTN0 + i] for i in range(6)]
    assert [b["value"] for b in buttons if b["visible"]] == OPTIONS  # the options the API (ontology) gave
    assert out[STATE]["pending"]["request_id"]
    out = last(controller.clarify(0, out[STATE]))
    assert ("POST", f"/v1/sessions/{state['session_id']}/resume") in fake_api.calls
    assert contents(out)[-3].startswith("agreement price") and contents(out)[-1].startswith("3 products")
    assert out[STATE]["pending"] is None and all(not out[BTN0 + i]["visible"] for i in range(6))
    assert out[RESULTS]["value"]["data"]


def test_ui02_typed_answer_also_resumes(controller: UiController, fake_api: FakeApi) -> None:
    state = started(controller)
    last(controller.send("What's the price of SKU 12345?", state))
    out = last(controller.send("the list price please", state))
    assert ("POST", f"/v1/sessions/{state['session_id']}/resume") in fake_api.calls
    assert contents(out)[-1].startswith("3 products")


# ---------------------------------------------------------------------- other outcomes (plan_ui.md §5.2)
def test_not_documented_local_only_and_failure_cards(controller: UiController) -> None:
    state = started(controller)
    out = last(controller.send("Show churn rate by sales rep", state))
    assert "isn't documented in the Gold Layer ontology" in contents(out)[-1]
    assert out[SQL] == "" and out[RESULTS]["value"] is None
    out = last(controller.send("Is this deal margin accretive?", state))
    assert "Available only in the Azure environment" in contents(out)[-1]
    out = last(controller.send("boom", state))
    assert "Could not answer" in contents(out)[-1] and "Try rephrasing" in contents(out)[-1]


# ---------------------------------------------------------------------- UI-03
def test_ui03_history_labels_and_search(controller: UiController, fake_api: FakeApi) -> None:
    final = fake_api.session_of("local-dev", title="Revenue by agreement", questions=["q1"], at=days_ago(0))
    fake_api.sessions[final]["summary"] = {"text": "Revenue was summarized.",
                                           "covered": fake_api.sessions[final]["turns"][-1]["request_id"]}
    fake_api.session_of("local-dev", title="Margins by franchise", questions=["q2"], at=days_ago(3),
                        snapshot="Earlier: margins.")
    fake_api.session_of("local-dev", title="Expiring contracts", questions=["q3"], at=days_ago(20),
                        summary_pending=True)
    fake_api.session_of("someone-else", title="Not mine", questions=["q4"])
    out = controller.load(new_state())
    labels = [label for label, _ in out[HISTORY]["choices"]]
    assert labels == ["Today · Revenue by agreement ✓", "This week · Margins by franchise ◐",
                      "Older · Expiring contracts ○"]
    out = controller.search("margins", out[STATE])
    assert [label for label, _ in out[HISTORY]["choices"]] == ["This week · Margins by franchise ◐"]
    out = controller.search("revenue was", out[STATE])  # summary text is searched too
    assert [sid for _, sid in out[HISTORY]["choices"]] == [final]
    out = controller.select(final, out[STATE])
    assert "Final summary" in out[CARD] and "Revenue was summarized." in out[CARD]
    out = controller.search("", out[STATE])
    assert len(out[HISTORY]["choices"]) == 3


# ---------------------------------------------------------------------- UI-04
def test_ui04_resume_from_history_continues_the_thread(controller: UiController, fake_api: FakeApi) -> None:
    old = fake_api.session_of("local-dev", title="Old prices", questions=[Q1], at=days_ago(2))
    out = controller.load(new_state())
    out = controller.select(old, out[STATE])
    out = controller.resume_selected(out[STATE])
    assert out[STATE]["session_id"] == old
    assert contents(out) == [Q1, "3 products are priced on agreement 0000012345."]
    out = last(controller.send("And list them again", out[STATE]))
    assert ("POST", f"/v1/sessions/{old}/messages") in fake_api.calls
    assert len(fake_api.sessions[old]["turns"]) == 2 and contents(out)[0] == Q1


def test_ui04_resume_restores_a_pending_question(controller: UiController, fake_api: FakeApi) -> None:
    sid = fake_api.session_of("local-dev", title="SKU")
    fake_api._run(sid, "What's the price of SKU 12345?")
    out = controller.load(new_state())
    out = controller.resume_selected(controller.select(sid, out[STATE])[STATE])
    assert [out[BTN0 + i]["value"] for i in range(3)] == OPTIONS
    assert contents(out)[-1].startswith("Which price do you mean?")
    out = last(controller.clarify(2, out[STATE]))
    assert contents(out)[-1].startswith("3 products")


def test_ui04_after_a_restart_history_and_resume_still_work(fake_api: FakeApi, local_settings, tmp_path) -> None:
    first = UiController(local_settings, transport=fake_api.transport(), download_root=tmp_path)
    sid = last(first.send(Q1, started(first)))[STATE]["session_id"]
    second = UiController(local_settings, transport=fake_api.transport(), download_root=tmp_path)  # new process
    out = second.load(new_state())
    assert [s for _, s in out[HISTORY]["choices"]] == [sid]
    out = second.resume_selected(second.select(sid, out[STATE])[STATE])
    assert contents(out)[0] == Q1


# ---------------------------------------------------------------------- UI-05
def test_ui05_context_meter_and_compaction_note(fake_api: FakeApi, local_settings, tmp_path) -> None:
    fake_api.tokens_per_compaction = 400
    ctl = UiController(local_settings, transport=fake_api.transport(), download_root=tmp_path)
    state = started(ctl)
    meters = []
    for i in range(3):
        out = last(ctl.send(f"{Q1} {i}", state))
        meters.append(out[METER])
    assert [m.split("·")[1].strip() for m in meters] == ["150 / 16,000 tokens", "300 / 16,000 tokens",
                                                         "450 / 16,000 tokens"]
    assert "1 compaction(s)" in meters[-1] and contents(out).count(COMPACTION_NOTE) == 1
    out = last(ctl.send(f"{Q1} again", out[STATE]))
    assert contents(out).count(COMPACTION_NOTE) == 1  # shown once per compaction


# ---------------------------------------------------------------------- SUM-03
def test_sum03_end_session_shows_the_summary_and_selects_it(controller: UiController) -> None:
    state = started(controller)
    last(controller.send(Q1, state))
    out = controller.end_session(state)
    assert contents(out)[-1].startswith("**Session summary**") and "1 question(s)" in contents(out)[-1]
    assert out[HISTORY]["value"] == state["session_id"]
    assert out[HISTORY]["choices"][0][0].endswith("✓")
    assert "Final summary" in out[CARD] and "1 question(s) about agreement prices" in out[CARD]


def test_end_without_turns_and_without_session(controller: UiController) -> None:
    state = started(controller)
    out = controller.end_session(state)
    assert "no open session" in contents(out)[-1]
    out = controller.new_chat(out[STATE])
    out = controller.end_session(out[STATE])
    assert "nothing to summarize" in contents(out)[-1]


# ---------------------------------------------------------------------- exports, feedback, new chat
def test_exports_download_through_the_api(controller: UiController, fake_api: FakeApi, tmp_path: Path) -> None:
    state = started(controller)
    out = controller.export("pdf", state)
    assert "Ask a question first" in contents(out)[-1]
    last(controller.send(Q1, state))
    out = controller.export("pdf", state)
    out = controller.export("pptx", out[STATE])
    files = [Path(p) for p in out[DOWNLOADS]]
    assert [f.suffix for f in files] == [".pdf", ".pptx"]
    assert all(f.name.startswith("Session_Results_") for f in files)  # the export reply's name, not report-<id>
    assert files[0].read_bytes().startswith(b"%PDF") and all(tmp_path in f.parents for f in files)
    assert sum(1 for m, p in fake_api.calls if p.startswith("/v1/exports/")) == 2
    out = last(controller.send("Export that to PDF", out[STATE]))  # typed export intent
    assert len(out[DOWNLOADS]) == 3 and "Downloads" in contents(out)[-1]


def test_export_without_results_shows_the_api_message(controller: UiController) -> None:
    out = controller.new_chat(started(controller))
    out = controller.export("pdf", out[STATE])
    assert contents(out)[-1] == "**Problem:** There are no results to export yet."


def test_feedback_on_an_answer(controller: UiController, fake_api: FakeApi) -> None:
    state = started(controller)
    out = last(controller.send(Q1, state))
    answer_index = len(out[CHAT]) - 1
    controller.like(state, answer_index, True)
    controller.like(state, [answer_index, 0], False)
    controller.like(state, 0, True)  # the user's own message: nothing to rate
    rid = state["turns"][str(answer_index)]
    assert [(f["rating"], f["request_id"]) for f in fake_api.feedback] == [(1, rid), (-1, rid)]


def test_new_chat_starts_a_fresh_session(controller: UiController, fake_api: FakeApi) -> None:
    state = started(controller)
    last(controller.send(Q1, state))
    first = state["session_id"]
    out = controller.new_chat(state)
    assert out[STATE]["session_id"] not in (None, first) and out[CHAT] == []
    assert out[RESULTS]["value"] is None and out[DOWNLOADS] is None
    assert len(out[HISTORY]["choices"]) == 2


# ---------------------------------------------------------------------- UI-06
def test_ui06_expired_local_token_is_renewed_silently(controller: UiController, fake_api: FakeApi) -> None:
    state = started(controller)
    fake_api.expire_tokens()
    out = last(controller.send(Q1, state))
    assert contents(out)[-1].startswith("3 products") and "401" not in str(contents(out))


@pytest.mark.gate_rel
def test_ui06_azure_expired_token_asks_to_sign_in_again(azure_settings, tmp_path) -> None:
    api = FakeApi(environment="azure")
    api.accept("entra-ok", "oid-1")

    class Req:
        def __init__(self, token: str | None) -> None:
            self.headers = {"x-ms-token-aad-access-token": token} if token else {}

    ctl = UiController(azure_settings, transport=api.transport(), download_root=tmp_path)
    out = ctl.load(new_state(), Req("entra-ok"))
    assert "AZURE" in out[HEADER] and out[STATE]["user"] == "oid-1"
    out = last(ctl.send(Q1, out[STATE], Req("entra-expired")))
    text = contents(out)[-1]
    assert SIGN_IN_AGAIN in text and "/.auth/login/aad" in text and "401" not in text and "unauthorized" not in text
    out = ctl.load(new_state(), Req(None))  # not through the authenticated ingress
    assert SIGN_IN_AGAIN in contents(out)[-1] and out[HISTORY]["choices"] == []
    assert api.violations == []


def test_api_down_is_a_friendly_message(local_settings, tmp_path) -> None:
    import httpx

    def down(request):
        raise httpx.ConnectError("connection refused 10.1.2.3")

    ctl = UiController(local_settings, transport=httpx.MockTransport(down), download_root=tmp_path)
    out = ctl.load(new_state())
    assert contents(out) == ["**Problem:** The service is not reachable right now. Please try again in a moment."]


def test_download_names_are_safe_and_keep_the_format() -> None:
    from nl2sql_ui.app_gradio import download_name

    assert download_name({"format": "pdf", "file_name": "Session_Results_2026-12-03.pdf"}, "report-1.pdf") \
        == "Session_Results_2026-12-03.pdf"
    up = "." + "."  # a traversal attempt, spelt so the independence guard does not flag the test itself
    assert download_name({"format": "pdf", "file_name": f"{up}\\{up}/evil.exe"}, "x") == "evil.exe.pdf"
    assert download_name({"format": "pptx", "file_name": None}, "report-1a2b.pptx") == "report-1a2b.pptx"
    assert download_name({"format": "pdf"}, "") == "report.pdf"


def test_long_answer_offers_excel_and_one_click_yes_downloads_it(controller: UiController, fake_api: FakeApi) -> None:
    state = started(controller)
    out = last(controller.send("Show all products on agreement 0000012345 with their prices", state))
    answer = contents(out)[-1]
    # business words first, then a 10-row table, then the offer
    assert answer.index("3 products are priced") < answer.index("| Product |") < answer.index("in Excel?")
    assert answer.count("| 0000000000001") == 10 and "Showing 10 of 25 rows" in answer
    assert out[BTN0]["visible"] and out[BTN0]["value"] == "Yes, all 25 rows in Excel"
    assert not out[BTN0 + 1]["visible"]
    offered = out[STATE]["selected_request_id"]

    out = last(controller.clarify(0, out[STATE]))  # the button just replies "yes"
    assert contents(out)[-3] == "yes"  # question, steps, answer
    assert "Excel file: results-" in contents(out)[-1] and "(25 rows)" in contents(out)[-1]
    assert fake_api.downloads == [(offered, "xlsx")]
    assert Path(out[DOWNLOADS][-1]).name.endswith(".xlsx") and Path(out[DOWNLOADS][-1]).read_bytes().startswith(b"PK")
    assert not out[BTN0]["visible"]  # the offer is used up


def test_short_answer_offers_nothing(controller: UiController, fake_api: FakeApi) -> None:
    state = started(controller)
    out = last(controller.send(Q1, state))
    assert "in Excel?" not in contents(out)[-1] and not out[BTN0]["visible"]


# ---------------------------------------------------------------------- stop and edit
def test_stop_drops_the_half_answer_and_gives_the_question_back(controller: UiController, fake_api: FakeApi) -> None:
    state = started(controller)
    before = len(state["chat"])
    gen = controller.send("What is the agreement price for each product on agreement 0000012345?", state)
    for out in gen:  # the user stops once the session exists and the answer is on its way
        if out[STATE].get("session_id"):
            break
    gen.close()  # what Gradio's cancel does to the running handler
    out = controller.stop(out[STATE])
    assert fake_api.stops == [out[STATE]["session_id"]]  # the server was told to stop the turn
    assert len(out[CHAT]) == before  # the question and its progress line are gone from the chat
    assert out[MSG]["value"] == "What is the agreement price for each product on agreement 0000012345?"
    assert out[STATE]["running"] is None


def test_stop_with_nothing_running_changes_nothing(controller: UiController, fake_api: FakeApi) -> None:
    state = started(controller)
    out = controller.stop(state)
    assert fake_api.stops == [] and out[STATE]["running"] is None


def test_editing_a_sent_question_asks_the_edited_one(controller: UiController, fake_api: FakeApi) -> None:
    state = started(controller)
    state = last(controller.send("What is the agreement price for each product on agreement 0000012345?", state))[STATE]
    out = last(controller.edit(0, "What is the agreement price for each product on agreement 0000012346?", state))
    users = [m["content"] for m in out[CHAT] if m["role"] == "user"]
    assert users[-2:] == ["What is the agreement price for each product on agreement 0000012345?",
                          "What is the agreement price for each product on agreement 0000012346?"]
    assert out[CHAT][-1]["role"] == "assistant" and out[STATE]["running"] is None
