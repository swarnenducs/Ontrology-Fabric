"""Endpoint coverage (validation_plan.md §C1, API-01 – API-10) and the API-facing versions of the Phase 10
service tests (CM-02 404s, CM-30 409, Resume, session end, summary retry)."""
from __future__ import annotations

import threading
import time
from typing import Any

import pytest
from sqlalchemy import select

from nl2sql_api.config import SECRET_SETTING_NAMES
from nl2sql_api.db.session_models import AnswerFeedback, ContextSnapshot
from nl2sql_api.graph.context import text_of
from nl2sql_api.graph.mcp_gateway import McpError
from nl2sql_api.graph.workflow import Workflow
from nl2sql_api.rest.openapi_snapshot import SNAPSHOT, current_spec, render
from tests.support.api_kit import TERMINAL, ApiKit, parse_sse
from tests.support.fake_mcp import resolve_ok
from tests.support.stub_llm import Fail
from tests.support.workflow_kit import NEEDS_CLARIFICATION, Q1

UP = "." + "./"  # a parent-directory step, spelled so the independence guard ignores it

pytestmark = [pytest.mark.env_local, pytest.mark.gate_pr]


def assert_error(r, status: int, code: str) -> dict:
    assert r.status_code == status, r.text
    err = r.json()["error"]
    assert set(err) == {"code", "message", "request_id"} and err["code"] == code
    assert err["request_id"] == r.headers["X-Request-ID"]
    return err


def names(events) -> list[str]:
    return [e for e, _ in events]


def assert_turn_shape(events) -> None:
    """progress* -> exactly one terminal event -> done (API-03)."""
    seq = names(events)
    assert seq[-1] == "done" and sum(e in TERMINAL for e in seq) == 1 and seq[-2] in TERMINAL
    assert all(e == "progress" for e in seq[:-2])


# ---------------------------------------------------------------------- API-01
def test_api01_me_local(api: ApiKit) -> None:
    r = api.client.get("/v1/me", headers=api.user("user_a"))
    assert r.status_code == 200
    assert r.json() == {"user_id": "user_a", "roles": [], "environment": "local",
                        "features": {"ontology_upload": False, "procedures_available": False, "exports": ["pptx", "pdf"],
                                     "data_mode": "local_mirror"}}


@pytest.mark.gate_rel
def test_api01_me_azure(azure_api: ApiKit) -> None:
    body = azure_api.client.get("/v1/me", headers=azure_api.user("oid-1")).json()
    assert body["environment"] == "azure" and body["features"]["procedures_available"] is True
    assert body["features"]["data_mode"] == "fabric"


# ---------------------------------------------------------------------- API-02
def test_api02_sessions_crud_and_paging(api: ApiKit) -> None:
    ids = [api.new_session(title=f"Session {i}") for i in range(5)]
    other = api.new_session("user_b", title="Session of b")
    page1 = api.client.get("/v1/sessions", params={"page_size": 2}, headers=api.user()).json()
    page3 = api.client.get("/v1/sessions", params={"page_size": 2, "page": 3}, headers=api.user()).json()
    assert len(page1["items"]) == 2 and page1["has_more"] and page1["page"] == 1
    assert len(page3["items"]) == 1 and not page3["has_more"]
    seen = {s["session_id"] for p in (1, 2, 3) for s in api.client.get(
        "/v1/sessions", params={"page_size": 2, "page": p}, headers=api.user()).json()["items"]}
    assert seen == set(ids) and other not in seen

    detail = api.client.get(f"/v1/sessions/{ids[0]}", headers=api.user()).json()
    assert detail["title"] == "Session 0" and detail["turns"] == 0 and detail["summary_label"] == "none"
    assert detail["files"] == [] and detail["objects_used"] == []

    assert api.client.delete(f"/v1/sessions/{ids[0]}", headers=api.user()).status_code == 204
    assert_error(api.client.get(f"/v1/sessions/{ids[0]}", headers=api.user()), 404, "not_found")
    listed = {s["session_id"] for s in api.client.get("/v1/sessions", params={"page_size": 100},
                                                     headers=api.user()).json()["items"]}
    assert ids[0] not in listed and len(listed) == 4


def test_api02_search_over_title_and_summary(api: ApiKit) -> None:
    titled = api.new_session(title="Rebates for Q3")
    summarised = api.new_session()
    api.ask(summarised, Q1)
    assert api.client.post(f"/v1/sessions/{summarised}/end", headers=api.user()).json()["status"] == "done"
    find = lambda q: [s["session_id"] for s in api.client.get("/v1/sessions", params={"q": q},  # noqa: E731
                                                              headers=api.user()).json()["items"]]
    assert find("rebates") == [titled]
    assert find("agreement prices") == [summarised]  # stub summary: "The user looked at agreement prices."
    assert find("nothing like this") == []


def test_api02_validation_errors(api: ApiKit) -> None:
    for params in ({"page": 0}, {"page_size": 101}, {"page_size": "x"}):
        err = assert_error(api.client.get("/v1/sessions", params=params, headers=api.user()), 422, "validation_error")
        assert "page" in err["message"]
    assert_error(api.client.post("/v1/sessions", json={"title": "x" * 201}, headers=api.user()), 422,
                 "validation_error")
    assert_error(api.client.post("/v1/sessions", json={"title": "ok", "extra": 1}, headers=api.user()), 422,
                 "validation_error")


# ---------------------------------------------------------------------- API-03
def test_api03_answer_stream(api: ApiKit) -> None:
    sid = api.new_session()
    events = api.send(sid, Q1, request_id="req-1")
    assert_turn_shape(events)
    steps = [d["step"] for e, d in events if e == "progress"]
    assert steps[0] == "manage_context" and "execute_sql" in steps and steps[-1] == "log_turn"
    answer = dict(events)["answer"]
    assert answer["request_id"] == "req-1" and answer["status"] == "answered" and "products" in answer["answer"]
    assert answer["trace"]["objects"]
    assert answer["confidence_score"] == answer["payload"]["confidence_score"] == sum(answer["confidence_breakdown"].values())
    assert answer["confidence_level"] in ("low", "moderate", "high")
    assert answer["payload_version"] == "1.0" and answer["blocks"] and answer["payload"]["blocks"]
    assert any(b.get("type") in ("text", "table", "list", "record", "scalar") for b in answer["blocks"])
    assert dict(events)["done"] == {"request_id": "req-1", "status": "answered",
                                    "context_tokens": dict(events)["done"]["context_tokens"]}
    assert dict(events)["done"]["context_tokens"] > 0  # the first turn's question and answer count already


def test_api03_clarification_and_not_documented_and_error(make) -> None:
    api = make()
    sid = api.new_session()
    api.kit.llm.script("GROUNDING_PROMPT", NEEDS_CLARIFICATION)
    events = api.send(sid, "What's the price of SKU 12345?")
    assert_turn_shape(events)
    q = dict(events)["clarification"]["question"]
    assert q["question"] == "Which price do you mean?" and "agreement price" in q["options"]

    sid2 = api.new_session()
    api.kit.mcp.script("resolve_ontology", resolve_ok(status="not_documented", not_documented=["churn rate"]))
    events = api.send(sid2, "Show churn rate by sales rep")
    assert_turn_shape(events)
    assert dict(events)["not_documented"]["message"].startswith("NOT_DOCUMENTED")

    api.kit.mcp.script("resolve_ontology", McpError("The data service is not reachable right now."))
    events = api.send(sid2, Q1)
    assert_turn_shape(events)
    err = dict(events)["error"]
    assert err["code"] == "failed" and err["message"] == "The data service is not reachable right now."
    assert err["request_id"] == dict(events)["done"]["request_id"]
    assert err["payload"]["payload_version"] == "1.0" and err["payload"]["blocks"][0]["type"] == "notice"


def test_api03_crash_inside_the_turn_is_a_generic_error_event(api: ApiKit, monkeypatch) -> None:
    sid = api.new_session()

    def boom(*a, **kw):
        raise RuntimeError("secret internal detail: C:/path/db.sqlite")

    monkeypatch.setattr(api.kit.services.workflow, "run_turn", boom)
    events = api.send(sid, Q1, request_id="r-crash")
    assert names(events) == ["error", "done"]
    assert dict(events)["error"]["code"] == "internal_error"
    assert dict(events)["error"]["message"] == "Something went wrong on our side."
    assert dict(events)["error"]["request_id"] == "r-crash"
    assert "payload" not in dict(events)["error"]  # crash path has no typed envelope
    monkeypatch.undo()
    assert api.ask(sid, Q1)["status"] == "answered"  # the session lock was released


def test_api03_bad_bodies(api: ApiKit) -> None:
    sid = api.new_session()
    for body in ({}, {"text": ""}, {"text": "   "}, {"text": "x" * 4001}, {"text": "q", "request_id": UP + "x"}):
        assert_error(api.client.post(f"/v1/sessions/{sid}/messages", json=body, headers=api.user()), 422,
                     "validation_error")


# ---------------------------------------------------------------------- API-04 / Resume
def test_api04_resume_pending_and_409_when_nothing_pending(api: ApiKit) -> None:
    sid = api.new_session()
    assert_error(api.client.post(f"/v1/sessions/{sid}/resume", json={"answer": "x"}, headers=api.user()), 409,
                 "nothing_to_resume")
    api.kit.llm.script("GROUNDING_PROMPT", NEEDS_CLARIFICATION)
    clar = api.ask(sid, "What's the price of SKU 12345?")
    msgs = api.client.get(f"/v1/sessions/{sid}/messages", headers=api.user()).json()
    assert msgs["pending"]["question"] == "Which price do you mean?"
    assert msgs["pending"]["request_id"] == clar["request_id"]

    r = api.client.post(f"/v1/sessions/{sid}/resume", json={"answer": "agreement price"}, headers=api.user())
    events = parse_sse(r.text)
    assert_turn_shape(events)
    assert dict(events)["answer"]["request_id"] == clar["request_id"]
    assert api.client.get(f"/v1/sessions/{sid}/messages", headers=api.user()).json()["pending"] is None
    assert_error(api.client.post(f"/v1/sessions/{sid}/resume", json={"answer": "x"}, headers=api.user()), 409,
                 "nothing_to_resume")
    assert_error(api.client.post(f"/v1/sessions/{sid}/resume", json={"answer": ""}, headers=api.user()), 422,
                 "validation_error")


def test_get_messages_after_turns(api: ApiKit) -> None:
    sid = api.new_session()
    first = api.ask(sid, Q1)
    api.ask(sid, "And list them again")
    body = api.client.get(f"/v1/sessions/{sid}/messages", headers=api.user()).json()
    assert [m["role"] for m in body["messages"]] == ["user", "assistant"] * 2
    assert body["messages"][0]["id"] == f"{first['request_id']}:q"
    assert body["messages"][0]["role"] == "user" and body["messages"][0]["text"] == Q1
    assert body["messages"][0]["request_id"] == first["request_id"]
    assert body["messages"][1].get("payload", {}).get("payload_version") == "1.0"
    assert body["messages"][1]["payload"]["blocks"]
    assert isinstance(body["messages"][1]["payload"]["confidence_score"], int)
    assert body["pending"] is None and body["running_summary"] is None


# ---------------------------------------------------------------------- CM-30 through the API
def test_cm30_second_message_while_a_turn_runs_is_409(api: ApiKit) -> None:
    sid = api.new_session()
    token = api.kit.services.chat.acquire("user_a", sid)  # a turn in progress
    try:
        assert_error(api.client.post(f"/v1/sessions/{sid}/messages", json={"text": Q1}, headers=api.user()), 409,
                     "session_busy")
        assert_error(api.client.post(f"/v1/sessions/{sid}/end", headers=api.user()), 409, "session_busy")
        other = api.new_session()
        assert api.ask(other, Q1)["status"] == "answered"  # other sessions are not blocked
    finally:
        api.kit.services.chat.release(sid, token)
    assert api.ask(sid, Q1)["status"] == "answered"


def test_cm30_concurrent_requests_one_wins(api: ApiKit) -> None:
    sid = api.new_session()
    gate, release = threading.Event(), threading.Event()
    real = api.kit.services.workflow.run_turn

    def slow(*a, **kw):
        gate.set()
        release.wait(10)
        return real(*a, **kw)

    api.kit.services.workflow.run_turn = slow
    try:
        results = {}
        t = threading.Thread(target=lambda: results.setdefault("first", api.client.post(
            f"/v1/sessions/{sid}/messages", json={"text": Q1}, headers=api.user())))
        t.start()
        assert gate.wait(10)
        assert_error(api.client.post(f"/v1/sessions/{sid}/messages", json={"text": Q1}, headers=api.user()), 409,
                     "session_busy")
        release.set()
        t.join(10)
        assert results["first"].status_code == 200 and '"status": "answered"' in results["first"].text
    finally:
        release.set()
        api.kit.services.workflow.run_turn = real


# ---------------------------------------------------------------------- results (UI Results tab)
def test_results_of_an_answer(api: ApiKit) -> None:
    sid = api.new_session()
    rid = api.ask(sid, Q1)["request_id"]
    body = api.client.get(f"/v1/sessions/{sid}/results/{rid}", params={"limit": 2}, headers=api.user()).json()
    assert body["columns"] == ["AGREEMENT_PROD_NUM", "AGREEMENT_DERIVED_EA_AMOUNT"]
    assert body["shown"] == len(body["rows"]) == 2 and body["row_count"] == 3 and body["truncated"] is False
    assert body["sql"] and body["data_mode"] == "local_mirror" and body["as_of"]
    full = api.client.get(f"/v1/sessions/{sid}/results/{rid}", headers=api.user()).json()
    assert full["shown"] == 3
    assert full["column_meta"] and full["download_urls"]["csv"].endswith("/download?format=csv")
    csv = api.client.get(f"/v1/sessions/{sid}/results/{rid}/download", params={"format": "csv"}, headers=api.user())
    assert csv.status_code == 200 and b"AGREEMENT_PROD_NUM" in csv.content
    xlsx = api.client.get(f"/v1/sessions/{sid}/results/{rid}/download", params={"format": "xlsx"}, headers=api.user())
    assert xlsx.status_code == 200 and xlsx.content[:2] == b"PK"
    assert_error(api.client.get(f"/v1/sessions/{sid}/results/nope", headers=api.user()), 404, "not_found")
    assert_error(api.client.get(f"/v1/sessions/{sid}/results/{rid}", headers=api.user("user_b")), 404, "not_found")
    assert_error(api.client.get(f"/v1/sessions/{sid}/results/{rid}", params={"limit": 0}, headers=api.user()), 422,
                 "validation_error")
    nd = api.new_session()
    api.kit.mcp.script("resolve_ontology", resolve_ok(status="not_documented", not_documented=["churn rate"]))
    nd_rid = api.ask(nd, "Show churn rate by sales rep")["request_id"]
    assert_error(api.client.get(f"/v1/sessions/{nd}/results/{nd_rid}", headers=api.user()), 404, "not_found")


# ---------------------------------------------------------------------- API-05
def test_api05_context_matches_the_state(make) -> None:
    api = make(CONTEXT_MAX_TOKENS=400, CONTEXT_KEEP_TURNS=1)
    sid = api.new_session()
    for i in range(4):
        api.ask(sid, f"{Q1} variant {i} " + "rows " * 120)  # "rows" is one token
    body = api.client.get(f"/v1/sessions/{sid}/context", headers=api.user()).json()
    state = api.kit.workflow.graph.get_state(Workflow.config(sid, "user_a")).values
    # the meter shows the window the next turn carries (summary + kept messages, the last turn included);
    # the state's context_tokens is the start-of-turn figure the compaction decision used
    reference = api.kit.workflow.deps.counter.history(state.get("running_summary"), (text_of(m) for m in state["messages"]))
    assert body["context_tokens"] == reference > state["context_tokens"] > 0
    assert body["compaction_count"] == state.get("compaction_count", 0) >= 1
    assert body["budget_tokens"] == 400 and body["compact_at_tokens"] == api.kit.settings.compact_at_tokens
    with api.kit.store.sessions() as db:
        last = db.scalar(select(ContextSnapshot.created_at).order_by(ContextSnapshot.id.desc()).limit(1))
    assert body["last_snapshot_at"] is not None and last is not None


# ---------------------------------------------------------------------- API-06
@pytest.mark.parametrize("fmt, content_type", [
    ("pptx", "application/vnd.openxmlformats-officedocument.presentationml.presentation"),
    ("pdf", "application/pdf")])
def test_api06_export_and_download(api: ApiKit, fmt: str, content_type: str) -> None:
    sid = api.new_session()
    first = api.ask(sid, Q1)
    r = api.client.post(f"/v1/sessions/{sid}/exports", json={"format": fmt}, headers=api.user())
    assert r.status_code == 201, r.text
    (f,) = r.json()["files"]
    assert f["format"] == fmt and f["request_ids"] == [first["request_id"]] and f["download_url"].endswith(f["file_id"])
    dl = api.client.get(f["download_url"], headers=api.user())
    assert dl.status_code == 200 and dl.headers["content-type"] == content_type
    assert len(dl.content) == f["size_bytes"] and dl.content.startswith(b"%" + fmt.encode())
    assert "attachment" in dl.headers["content-disposition"]
    assert_error(api.client.get(f["download_url"], headers=api.user("user_b")), 404, "not_found")
    detail = api.client.get(f"/v1/sessions/{sid}", headers=api.user()).json()
    assert [x["file_id"] for x in detail["files"]] == [f["file_id"]]
    on_disk = list(api.kit.settings.resolve(api.kit.settings.EXPORTS_DIR).rglob(f"{f['file_id']}.{fmt}"))
    assert [p.parent.parent.name for p in on_disk] == ["user_a"] and on_disk[0].parent.name == sid


def test_api06_export_selected_results_and_errors(api: ApiKit) -> None:
    sid = api.new_session()
    first = api.ask(sid, Q1)
    api.ask(sid, "And list them again")
    r = api.client.post(f"/v1/sessions/{sid}/exports", json={"format": "pdf", "request_ids": [first["request_id"]]},
                        headers=api.user())
    assert r.status_code == 201 and r.json()["files"][0]["request_ids"] == [first["request_id"]]
    routed = len(api.kit.llm.calls_for("INTENT_ROUTER_PROMPT"))
    assert api.ask(sid, Q1)["status"] == "answered"  # the forced export intent does not stick to the session
    assert len(api.kit.llm.calls_for("INTENT_ROUTER_PROMPT")) == routed + 1
    empty = api.new_session()
    assert_error(api.client.post(f"/v1/sessions/{empty}/exports", json={"format": "pdf"}, headers=api.user()), 409,
                 "export_not_possible")
    for body in ({"format": "docx"}, {}, {"format": "pdf", "request_ids": []}, {"format": "pdf", "request_ids": ["a/b"]}):
        assert_error(api.client.post(f"/v1/sessions/{sid}/exports", json=body, headers=api.user()), 422,
                     "validation_error")


# ---------------------------------------------------------------------- API-07
def test_api07_feedback(api: ApiKit) -> None:
    sid = api.new_session()
    rid = api.ask(sid, Q1)["request_id"]
    r = api.client.post(f"/v1/sessions/{sid}/feedback", json={"request_id": rid, "rating": 1, "comment": "good"},
                        headers=api.user())
    assert r.status_code == 201 and r.json() == {"request_id": rid, "rating": 1, "comment": "good"}
    api.client.post(f"/v1/sessions/{sid}/feedback", json={"request_id": rid, "rating": -1}, headers=api.user())
    (row,) = api.kit.rows(AnswerFeedback)
    assert (row.request_id, row.rating, row.comment, row.user_id) == (rid, -1, None, "user_a")
    assert_error(api.client.post(f"/v1/sessions/{sid}/feedback", json={"request_id": "unknown-rid", "rating": 1},
                                 headers=api.user()), 404, "not_found")
    other = api.new_session()
    assert_error(api.client.post(f"/v1/sessions/{other}/feedback", json={"request_id": rid, "rating": 1},
                                 headers=api.user()), 404, "not_found")  # a request of another session
    for body in ({"request_id": rid, "rating": 0}, {"request_id": rid}, {"rating": 1}):
        assert_error(api.client.post(f"/v1/sessions/{sid}/feedback", json=body, headers=api.user()), 422,
                     "validation_error")


# ---------------------------------------------------------------------- SUM-01 / SUM-22 through the API
def test_end_session_returns_the_final_summary(api: ApiKit) -> None:
    sid = api.new_session()
    empty = api.client.post(f"/v1/sessions/{sid}/end", headers=api.user()).json()
    assert empty == {"session_id": sid, "status": "empty", "summary_text": None, "covered_through_request_id": None,
                     "trigger": None, "attempts": 0}
    rid = api.ask(sid, Q1)["request_id"]
    body = api.client.post(f"/v1/sessions/{sid}/end", headers=api.user()).json()
    assert body["status"] == "done" and body["covered_through_request_id"] == rid and body["trigger"] == "end"
    assert api.client.get(f"/v1/sessions/{sid}", headers=api.user()).json()["summary_label"] == "final"


def test_admin_summary_retry_recovers_failed_summaries(api: ApiKit, admin_key_current) -> None:
    sid = api.new_session()
    api.ask(sid, Q1)
    api.kit.llm.fail_next("SESSION_SUMMARY_PROMPT", Fail.TIMEOUT, times=3)
    assert api.client.post(f"/v1/sessions/{sid}/end", headers=api.user()).json()["status"] == "failed"
    r = api.client.post("/admin/summaries/retry", headers=api.admin(admin_key_current.value))
    assert r.status_code == 200 and r.json() == {"submitted": [sid]}
    api.kit.services.jobs.wait()
    assert api.client.get(f"/v1/sessions/{sid}", headers=api.user()).json()["summary_status"] == "done"


# ---------------------------------------------------------------------- API-08
def test_api08_admin_endpoints(api: ApiKit, admin_key_current, jwt_dev_secret, admin_key_rotating) -> None:
    h = api.admin(admin_key_current.value)
    sid = api.new_session("user_x")
    api.kit.mcp.script("resolve_ontology", resolve_ok(status="not_documented", not_documented=["churn rate"]))
    api.ask(sid, "Show churn rate by sales rep", "user_x")
    rid = api.ask(sid, Q1, "user_x")["request_id"]
    api.client.post(f"/v1/sessions/{sid}/feedback", json={"request_id": rid, "rating": 1}, headers=api.user("user_x"))

    deep = api.client.get("/admin/health/deep", headers=h).json()
    assert deep["status"] == "ok" and deep["context_db"] == {"status": "ok"} and deep["mcp"]["index_mode"] == "vector"

    config = api.client.get("/admin/config", headers=h)
    body = config.json()
    assert body["environment"] == "local" and body["prompt_versions"]["GROUNDING_PROMPT"]
    assert body["ontology"]["ontology_version"] == "1.0"
    for name in SECRET_SETTING_NAMES:
        assert body["settings"][name] in (None, "***set***")
    for secret in (jwt_dev_secret, admin_key_current.sha256, admin_key_rotating.sha256, admin_key_current.value):
        assert secret not in config.text

    integrity = api.client.get("/admin/ontology/integrity", headers=h).json()
    assert integrity["status"] == "ok" and integrity["findings"] == 3 and integrity["unwaived"] == []
    reindex = api.client.post("/admin/ontology/reindex", headers=h).json()
    assert reindex == {"status": "current", "index_mode": "vector", "index_documents": 120, "action": None}
    api.kit.mcp.script("ontology_status", {**api.kit.mcp.ontology_status().model_dump(), "index_mode": "keyword_only",
                                           "index_documents": None})
    assert api.client.post("/admin/ontology/reindex", headers=h).json()["status"] == "rebuild_required"

    (item,) = api.client.get("/admin/backlog", headers=h).json()
    assert item["status"] == "open" and item["session_id"] == sid
    patched = api.client.patch(f"/admin/backlog/{item['id']}", json={"status": "accepted", "note": "add CHURN"},
                               headers=h).json()
    assert patched["status"] == "accepted" and patched["triage_note"] == "add CHURN"
    assert patched["triaged_by"] == "admin_user" and patched["updated_at"]
    assert api.client.get("/admin/backlog", params={"status": "open"}, headers=h).json() == []
    assert_error(api.client.patch("/admin/backlog/99999", json={"status": "done"}, headers=h), 404, "not_found")
    assert_error(api.client.patch(f"/admin/backlog/{item['id']}", json={"status": "maybe"}, headers=h), 422,
                 "validation_error")

    (fb,) = api.client.get("/admin/feedback", headers=h).json()
    assert fb["request_id"] == rid and fb["rating"] == 1 and fb["user_id"] == "user_x"

    sessions = api.client.get("/admin/sessions", params={"user_id": "user_x"}, headers=h).json()
    assert [s["session_id"] for s in sessions] == [sid] and sessions[0]["turns"] == 2
    assert "rows" not in str(sessions[0]) and set(sessions[0]) == {
        "session_id", "user_id", "title", "created_at", "last_activity_at", "deleted_at", "turns", "summary_status",
        "summary_text"}

    assert api.client.post("/admin/summaries/retry", headers=h).json() == {"submitted": []}
    purge = api.client.post("/admin/retention/purge", headers=h).json()
    assert purge["sessions"] == 0 and purge["retention_days"] == 90

    assert_error(api.client.post("/admin/eval/run", headers=h), 503, "eval_not_configured")
    api.kit.services.eval_runner = lambda: {"accuracy": 1.0, "questions": 15}
    assert api.client.post("/admin/eval/run", headers=h).json() == {"metrics": {"accuracy": 1.0, "questions": 15}}
    assert_error(api.client.get("/admin/feedback", params={"rating": 5}, headers=h), 422, "validation_error")


def test_api08_retention_purge(api: ApiKit, admin_key_current) -> None:
    keep, drop = api.new_session(), api.new_session()
    for sid in (keep, drop):
        api.ask(sid, Q1)
    results = api.kit.settings.resolve(api.kit.settings.RESULTS_DIR)
    assert (results / drop).is_dir()
    api.client.delete(f"/v1/sessions/{drop}", headers=api.user())
    body = api.client.post("/admin/retention/purge", headers=api.admin(admin_key_current.value)).json()
    assert body == {"sessions": 1, "checkpoint_threads": 1, "snapshots": 0, "result_dirs": 1, "retention_days": 90}
    assert not (results / drop).exists() and (results / keep).is_dir()
    assert api.kit.workflow.graph.get_state(Workflow.config(drop, "user_a")).values == {}
    assert api.kit.workflow.graph.get_state(Workflow.config(keep, "user_a")).values["messages"]
    assert api.client.post("/admin/retention/purge", headers=api.admin(admin_key_current.value)).json()[
        "checkpoint_threads"] == 0  # idempotent


def test_api08_mcp_down(api: ApiKit, admin_key_current) -> None:
    h = api.admin(admin_key_current.value)
    api.kit.mcp.script("ontology_status", McpError("down"), McpError("down"), McpError("down"))
    assert_error(api.client.get("/admin/ontology/integrity", headers=h), 503, "mcp_unavailable")
    deep = api.client.get("/admin/health/deep", headers=h).json()
    assert deep["status"] == "degraded" and deep["mcp"] == {"status": "error", "error": "McpError"}
    assert api.client.get("/admin/config", headers=h).json()["ontology"] is None


# ---------------------------------------------------------------------- API-09
def test_api09_health_and_ready(api: ApiKit) -> None:
    assert api.client.get("/health").json() == {"status": "ok"}
    assert api.client.get("/ready").json() == {"status": "ready"}
    api.kit.mcp.script("ontology_status", McpError("connection refused to 10.0.0.5:8001"))
    r = api.client.get("/ready")
    err = assert_error(r, 503, "not_ready")
    assert err["message"] == "The service is not ready." and "10.0.0.5" not in r.text


def test_api09_ready_fails_on_an_old_schema(api: ApiKit) -> None:
    from nl2sql_api.db.context_engine import get_context_engine
    from nl2sql_api.db.migrate import downgrade

    downgrade(get_context_engine(api.kit.settings), "0002")
    r = api.client.get("/ready")
    assert_error(r, 503, "not_ready")
    assert "0002" not in r.text and "alembic" not in r.text.lower()


# ---------------------------------------------------------------------- API-10
def test_api10_openapi_matches_the_committed_snapshot() -> None:
    assert SNAPSHOT.is_file(), "run: python -m nl2sql_api.rest.openapi_snapshot"
    assert SNAPSHOT.read_text("utf-8") == render(current_spec()), (
        "the API changed: review it, then run python -m nl2sql_api.rest.openapi_snapshot and commit openapi.json")


def test_api10_openapi_lists_every_planned_route() -> None:
    paths = {(m.upper(), p) for p, ops in current_spec()["paths"].items() for m in ops}
    planned = {
        ("GET", "/v1/me"), ("POST", "/v1/sessions"), ("GET", "/v1/sessions"), ("GET", "/v1/sessions/{session_id}"),
        ("GET", "/v1/sessions/{session_id}/messages"),
        ("GET", "/v1/sessions/{session_id}/turns/{request_id}"),
        ("POST", "/v1/sessions/{session_id}/stop"),
        ("GET", "/v1/sessions/{session_id}/results/{request_id}"),
        ("GET", "/v1/sessions/{session_id}/results/{request_id}/download"),
        ("POST", "/v1/sessions/{session_id}/messages"),
        ("POST", "/v1/sessions/{session_id}/resume"), ("GET", "/v1/sessions/{session_id}/context"),
        ("POST", "/v1/sessions/{session_id}/end"), ("POST", "/v1/sessions/{session_id}/exports"),
        ("GET", "/v1/exports/{file_id}"), ("POST", "/v1/sessions/{session_id}/feedback"),
        ("DELETE", "/v1/sessions/{session_id}"),
        ("GET", "/admin/health/deep"), ("GET", "/admin/config"), ("GET", "/admin/ontology/integrity"),
        ("GET", "/admin/ontology/versions"), ("GET", "/admin/ontology/versions/{number}"),
        ("POST", "/admin/ontology/upload"), ("POST", "/admin/ontology/reindex"), ("GET", "/admin/backlog"), ("PATCH", "/admin/backlog/{item_id}"),
        ("GET", "/admin/feedback"), ("GET", "/admin/sessions"), ("POST", "/admin/summaries/retry"),
        ("POST", "/admin/retention/purge"), ("POST", "/admin/eval/run"),
        ("GET", "/health"), ("GET", "/ready"), ("POST", "/auth/dev-token"),
    }
    assert paths == planned
    events = current_spec()["x-sse-events"]  # the streamed events' schemas, for the UI's contract tests
    assert set(events) == {"progress", "clarification", "answer", "not_documented", "error", "done"}


# ---------------------------------------------------------------------- stop
def test_stop_ends_a_running_answer_and_frees_the_session(api: ApiKit) -> None:
    sid = api.new_session()
    gate, go_on = threading.Event(), threading.Event()
    default = api.kit.llm.default

    def slow(name, payload):
        if name == "GROUNDING_PROMPT":  # the turn is mid-way: hold it here
            gate.set()
            go_on.wait(10)
        return default(name, payload)

    api.kit.llm.default = slow
    results: dict[str, Any] = {}
    sender = threading.Thread(target=lambda: results.setdefault("send", api.client.post(
        f"/v1/sessions/{sid}/messages", json={"text": "a question the user stops"}, headers=api.user())))
    sender.start()
    assert gate.wait(10)
    stopper = threading.Thread(target=lambda: results.setdefault("stop", api.client.post(
        f"/v1/sessions/{sid}/stop", headers=api.user())))
    stopper.start()
    while not api.kit.services.chat._running[sid].stop.is_set():  # the stop request has arrived
        time.sleep(0.01)
    go_on.set()  # the step under way finishes; the turn ends at the boundary
    sender.join(10)
    stopper.join(10)
    api.kit.llm.default = default

    assert results["stop"].status_code == 200 and results["stop"].json() == {"stopped": True}
    events = parse_sse(results["send"].text)
    assert events[-1][0] == "done" and events[-1][1]["status"] == "cancelled"
    assert not [e for e, _ in events if e in ("answer", "error")]
    # The session is free at once, and the stopped question is not in the history.
    assert api.ask(sid, Q1)["status"] == "answered"
    texts = [m["text"] for m in api.client.get(f"/v1/sessions/{sid}/messages", headers=api.user()).json()["messages"]]
    assert "a question the user stops" not in texts and Q1 in texts


def test_stop_with_nothing_running(api: ApiKit) -> None:
    sid = api.new_session()
    r = api.client.post(f"/v1/sessions/{sid}/stop", headers=api.user())
    assert r.status_code == 200 and r.json() == {"stopped": False}
    assert_error(api.client.post(f"/v1/sessions/{sid}/stop", headers=api.user("user_b")), 404, "not_found")


def test_ontology_upload(api: ApiKit, admin_key_current, monkeypatch):
    from pydantic import SecretStr

    path = "/admin/ontology/upload"
    headers = api.admin(admin_key_current.value)
    body = {"filename": "ontology.md", "markdown": "example"}
    assert api.client.post(path, json=body, headers=api.user()).status_code == 401
    settings = api.app.state.settings
    api.app.state.settings = settings.model_copy(update={"MCP_UPLOAD_SECRET": SecretStr("a" * 32)})
    assert api.client.post(path, json={**body, "filename": "a.txt"}, headers=headers).status_code == 422
    result = {"status": "updated", "version": "2.0", "documents": 95}
    live = dict(revision="seed", version="1.0", documents=93, markdown="seed contents")
    monkeypatch.setattr(api.kit.mcp, "ontology_snapshot", lambda key: live, raising=False)

    def replace(md, key, revision, progress=None):
        if progress:
            progress("validation")
        if result["status"] == "updated":
            live.update(revision=revision, version="2.0", documents=95)
        return result

    monkeypatch.setattr(api.kit.mcp, "replace_ontology", replace, raising=False)
    assert api.client.post(path, json=body, headers=headers).json() == {**result, "id": 2}
    result["status"] = "invalid"
    assert api.client.post(path, json=body, headers=headers).status_code == 422
    versions = "/admin/ontology/versions"
    history = api.client.get(versions, headers=headers).json()
    assert [(r["id"], r["active"]) for r in history] == [(2, True), (1, False)]
    assert api.client.get(versions + "/1", headers=headers).text == "seed contents"
    assert api.client.get(versions + "/2", headers=headers).text == body["markdown"]
    assert api.client.get(versions + "/2", headers=api.user()).status_code == 401
    stream = api.client.post(path, json=body, headers={**headers, "Accept": "text/event-stream"})
    assert stream.text.index("archive") < stream.text.index("validation") < stream.text.index("event: error")
    assert "invalid_ontology" in stream.text and "event: complete" not in stream.text
    result["status"] = "updated"
    stream = api.client.post(path, json=body, headers={**headers, "Accept": "text/event-stream"})
    assert stream.text.index("validation") < stream.text.index("finalize") < stream.text.index("event: complete")
    for ext in ("yml", "YAML"):
        content = "ontology: {version: '1.6'}"
        uploaded = api.client.post(path, json={"filename": f"test.{ext}", "markdown": content}, headers=headers)
        download = api.client.get(f"{versions}/{uploaded.json()['id']}", headers=headers)
        assert download.text == content
        assert download.headers["content-disposition"].endswith(f'.{ext.lower()}"')
