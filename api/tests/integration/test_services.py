"""Services (plan.md §9.4, §11a): session isolation and lifecycle, one turn per session, and every summary
trigger with its idempotency, retries and checks. Service-level versions of the CM / SUM tests; Phase 11
repeats the API-facing ones through REST."""
from __future__ import annotations

import threading
import time
from datetime import timedelta

import pytest
from freezegun import freeze_time
from sqlalchemy import update

from nl2sql_api.db import checkpointer as cp
from nl2sql_api.db import context_engine as ce
from nl2sql_api.db.session_models import ChatSession, ChatSessionLog, ContextSnapshot, OntologyBacklog, SessionSummary, utcnow
from nl2sql_api.graph.workflow import Workflow
from nl2sql_api.services.chat_service import NothingToResume, SessionBusy
from nl2sql_api.services.history_service import SessionNotFound
from tests.support.fake_mcp import query_ok, resolve_ok
from tests.support.stub_llm import Fail
from tests.support.workflow_kit import NEEDS_CLARIFICATION, Q1, Kit, _default, make_kit

pytestmark = [pytest.mark.env_local, pytest.mark.gate_pr]

A, B = "user-a", "user-b"
SUMMARY = "SESSION_SUMMARY_PROMPT"


@pytest.fixture
def make(local_settings):
    def build(**overrides) -> Kit:
        return make_kit(local_settings.model_copy(update=overrides))
    yield build
    cp.close_checkpointers()
    ce.dispose_engines()


@pytest.fixture
def kit(make) -> Kit:
    k = make()
    yield k
    k.services.jobs.stop()


def new_session(kit: Kit, user: str = A, *questions: str) -> str:
    sid = kit.services.history.create_session(user).session_id
    for q in questions:
        assert kit.services.chat.send(user, sid, q).status in ("answered", "not_documented")
    return sid


def summary_row(kit: Kit, sid: str) -> SessionSummary | None:
    return next((r for r in kit.rows(SessionSummary) if r.session_id == sid), None)


def state(kit: Kit, sid: str, user: str = A) -> dict:
    return kit.workflow.graph.get_state(Workflow.config(sid, user)).values


# ---------------------------------------------------------------------- isolation (CM-01, CM-02, CM-08)


def test_cm01_sessions_of_one_user_keep_separate_state(make) -> None:
    kit = make(CONTEXT_MAX_TOKENS=300, CONTEXT_KEEP_TURNS=1)
    kit.llm.script("ANSWER_SYNTHESIS_PROMPT", *[{"answer": "price " * 120}] * 4)
    s1 = new_session(kit, A, Q1, "second question", "third question", "fourth question")
    s2 = new_session(kit, A, "What is the agreement price on agreement 0000099999?")
    one, two = state(kit, s1), state(kit, s2)
    ids_one = {r["request_id"] for r in one["turn_results"]}
    assert ids_one and not ids_one & {r["request_id"] for r in two["turn_results"]}
    assert not {m.id for m in one["messages"]} & {m.id for m in two["messages"]}
    assert one["running_summary"] and not two.get("running_summary")


def test_cm02_another_user_reaches_nothing(kit: Kit) -> None:
    sid = new_session(kit, A, Q1)
    kit.services.chat.send(A, sid, "Export to PDF")
    (export,) = state(kit, sid)["files"]
    h, c = kit.services.history, kit.services.chat
    for call in (lambda: h.get_session(B, sid), lambda: h.turns(B, sid), lambda: h.delete_session(B, sid),
                 lambda: h.export_file(B, export["file_id"]), lambda: c.send(B, sid, "hi"),
                 lambda: c.resume(B, sid, "x"), lambda: c.end(B, sid), lambda: c.pending_question(B, sid)):
        with pytest.raises(SessionNotFound):
            call()
    assert h.list_sessions(B) == [] and h.export_file(A, export["file_id"])[0].is_file()
    assert h.get_session(A, sid).turns == 2  # untouched by B's attempts


def test_cm08_soft_deleted_session_is_unreachable(kit: Kit) -> None:
    sid = new_session(kit, A, Q1)
    kit.services.chat.send(A, sid, "Export to PDF")
    file_id = state(kit, sid)["files"][0]["file_id"]
    kit.services.history.delete_session(A, sid)
    h, c = kit.services.history, kit.services.chat
    assert [v.session_id for v in h.list_sessions(A)] == []
    for call in (lambda: h.get_session(A, sid), lambda: h.turns(A, sid), lambda: c.send(A, sid, "hi"),
                 lambda: c.resume(A, sid, "x"), lambda: h.export_file(A, file_id)):
        with pytest.raises(SessionNotFound):
            call()
    assert kit.services.summaries.summarize(sid, "end") is None


# ---------------------------------------------------------------------- restarts (CM-03, CM-04)


def test_cm03_state_survives_restart(make) -> None:
    kit = make()
    sid = new_session(kit, A, Q1, "And on agreement 0000099999?", "Which is the cheapest?")
    before = [(t.request_id, t.question) for t in kit.services.history.turns(A, sid)]
    cp.close_checkpointers()
    ce.dispose_engines()

    again = make()
    assert [(t.request_id, t.question) for t in again.services.history.turns(A, sid)] == before
    assert again.services.chat.send(A, sid, "And the most expensive?").status == "answered"
    history = again.llm.calls_for("INTENT_ROUTER_PROMPT")[0].payload["recent_turns"]
    assert [t["content"] for t in history if t["role"] == "user"] == [q for _, q in before]


def test_cm04_interrupt_survives_restart(make) -> None:
    kit = make()
    sid = new_session(kit, A)
    kit.llm.script("GROUNDING_PROMPT", NEEDS_CLARIFICATION)
    asked = kit.services.chat.send(A, sid, "What is the price on agreement 0000012345?")
    assert asked.status == "needs_input"
    cp.close_checkpointers()
    ce.dispose_engines()

    again = make()
    assert again.services.chat.pending_question(A, sid)["question"] == "Which price do you mean?"
    done = again.services.chat.resume(A, sid, "agreement price")
    assert done.status == "answered" and done.request_id == asked.request_id
    assert again.mcp.calls_to("resolve_ontology")[0]["clarifications"] == [{"term": "price", "meaning": "agreement price"}]
    with pytest.raises(NothingToResume):
        again.services.chat.resume(A, sid, "again")


# ---------------------------------------------------------------------- one turn per session (CM-30, CM-31)


def test_cm30_one_turn_per_session(kit: Kit) -> None:
    sid = new_session(kit, A)
    entered, release = threading.Event(), threading.Event()

    def slow_intent(name, payload):
        entered.set()
        assert release.wait(10)
        return _default(name, payload)

    kit.llm.script("INTENT_ROUTER_PROMPT", slow_intent)
    results: dict[str, object] = {}
    worker = threading.Thread(target=lambda: results.update(first=kit.services.chat.send(A, sid, Q1)))
    worker.start()
    assert entered.wait(10)
    with pytest.raises(SessionBusy):
        kit.services.chat.send(A, sid, "a second message at the same time")
    with pytest.raises(SessionBusy):
        kit.services.chat.end(A, sid)
    release.set()
    worker.join(10)
    assert results["first"].status == "answered"
    assert len(kit.services.history.turns(A, sid)) == 1
    assert len({m.additional_kwargs["request_id"] for m in state(kit, sid)["messages"]}) == 1
    assert kit.services.chat.send(A, sid, "now it is free").status == "answered"


def test_cm30_other_sessions_are_not_blocked(kit: Kit) -> None:
    s1, s2 = new_session(kit, A), new_session(kit, A)
    with kit.services.chat.session_lock(A, s1):
        assert kit.services.chat.send(A, s2, Q1).status == "answered"


def test_cm31_lock_released_when_the_turn_raises(kit: Kit, monkeypatch) -> None:
    sid = new_session(kit, A)
    real = kit.store.log_turn

    def broken(**kw):
        raise RuntimeError("context store down")

    monkeypatch.setattr(kit.store, "log_turn", broken)
    with pytest.raises(RuntimeError):
        kit.services.chat.send(A, sid, Q1)
    monkeypatch.setattr(kit.store, "log_turn", real)
    started = time.monotonic()
    assert kit.services.chat.send(A, sid, Q1).status == "answered"
    assert time.monotonic() - started < 5


def test_cm31_expired_lock_is_taken_over(kit: Kit) -> None:
    """A process that died mid-turn leaves a lease that expires after SESSION_LOCK_TTL_S."""
    sid = new_session(kit, A)
    with kit.store.sessions.begin() as db:
        db.execute(update(ChatSession).where(ChatSession.session_id == sid).values(
            lock_token="dead-process", locked_until=utcnow() - timedelta(seconds=1)))
    assert kit.services.chat.send(A, sid, Q1).status == "answered"


# ---------------------------------------------------------------------- summary triggers


def test_sum01_session_end_returns_the_summary(kit: Kit) -> None:
    sid = new_session(kit, A, Q1)
    result = kit.services.chat.end(A, sid)
    assert result.status == "done" and result.trigger == "end" and result.summary_text
    (row,) = kit.rows(SessionSummary)
    assert row.status == "done" and row.covered_through_request_id == kit.rows(ChatSessionLog)[0].request_id
    (view,) = kit.services.history.list_sessions(A)
    assert view.summary_label == "final" and view.summary_text == result.summary_text


def test_sum04_new_session_summarises_older_ones_in_the_background(kit: Kit) -> None:
    old1, old2 = new_session(kit, A, Q1), new_session(kit, A, "second session question")
    other_user = new_session(kit, B, Q1)
    gate = threading.Event()

    def slow_summary(name, payload):
        assert gate.wait(10)
        return _default(name, payload)

    kit.llm.script(SUMMARY, slow_summary, slow_summary)
    started = time.monotonic()
    fresh = kit.services.history.create_session(A)
    assert time.monotonic() - started < 1  # does not wait for the summaries
    gate.set()
    kit.services.jobs.wait()
    for sid in (old1, old2):
        row = summary_row(kit, sid)
        assert row.status == "done" and row.trigger == "new_session"
    assert summary_row(kit, fresh.session_id) is None and summary_row(kit, other_user) is None


def test_sum05_nothing_to_summarise(kit: Kit) -> None:
    empty = new_session(kit, A)
    done = new_session(kit, A, Q1)
    kit.services.chat.end(A, done)
    calls = len(kit.llm.calls_for(SUMMARY))
    kit.services.history.create_session(A)
    kit.services.jobs.wait()
    assert len(kit.llm.calls_for(SUMMARY)) == calls and summary_row(kit, empty) is None


def test_sum06_context_growth_gives_a_provisional_summary(make) -> None:
    kit = make(CONTEXT_MAX_TOKENS=300, CONTEXT_KEEP_TURNS=1)
    kit.llm.script("ANSWER_SYNTHESIS_PROMPT", *[{"answer": "price " * 120}] * 4)
    sid = new_session(kit, A, Q1, "second", "third")
    assert kit.count(ContextSnapshot) >= 1 and kit.count(SessionSummary) == 0
    (view,) = kit.services.history.list_sessions(A)
    assert view.summary_label == "provisional" and view.summary_text.startswith("Earlier:")


def test_sum07_final_summary_reads_the_snapshot_and_later_turns(make) -> None:
    kit = make(CONTEXT_MAX_TOKENS=300, CONTEXT_KEEP_TURNS=1)
    kit.llm.script("ANSWER_SYNTHESIS_PROMPT", *[{"answer": "price " * 120}] * 6)
    sid = new_session(kit, A, Q1, "second", "third", "fourth", "fifth")
    snaps = sorted(kit.rows(ContextSnapshot), key=lambda s: s.version)
    assert len(snaps) >= 2  # compacted twice
    kit.services.chat.end(A, sid)
    payload = kit.llm.calls_for(SUMMARY)[0].payload
    logged = [t.request_id for t in kit.services.history.turns(A, sid)]
    assert payload["earlier_summary"] == snaps[-1].summary_text
    assert [t["request_id"] for t in payload["turns"]] == logged[logged.index(snaps[-1].covered_through_request_id) + 1:]
    assert summary_row(kit, sid).covered_through_request_id == logged[-1]


def test_sum08_idle_sessions_are_summarised(kit: Kit) -> None:
    with freeze_time(utcnow()) as clock:
        idle, active = new_session(kit, A), new_session(kit, A)  # both exist before any turn (no new-session job)
        kit.services.chat.send(A, idle, Q1)
        clock.tick(timedelta(minutes=50))
        kit.services.chat.send(A, active, "later question")
        clock.tick(timedelta(minutes=11))
        assert kit.services.jobs.sweep() == [idle]
        kit.services.jobs.wait()
    row = summary_row(kit, idle)
    assert row.status == "done" and row.trigger == "idle" and summary_row(kit, active) is None


def test_sum08_idle_trigger_can_be_disabled(make) -> None:
    kit = make(SESSION_IDLE_SUMMARY_MIN=0)
    new_session(kit, A, Q1)
    assert kit.services.summaries.idle_sessions(utcnow() + timedelta(days=1)) == []


def test_sum09_session_continues_after_a_summary(kit: Kit) -> None:
    old = new_session(kit, A, Q1)
    kit.services.history.create_session(A)
    kit.services.jobs.wait()
    first = summary_row(kit, old)
    assert first.status == "done" and first.trigger == "new_session"
    kit.services.chat.send(A, old, "one more question")
    assert kit.services.history.get_session(A, old).summary_label == "provisional"  # summary is now behind
    kit.services.chat.end(A, old)
    again = summary_row(kit, old)
    assert again.id == first.id and again.trigger == "end"
    assert again.covered_through_request_id == kit.services.history.turns(A, old)[-1].request_id
    assert again.covered_through_request_id != first.covered_through_request_id
    assert again.updated_at > first.updated_at


# ---------------------------------------------------------------------- robustness (SUM-20 – SUM-23)


def test_sum20_concurrent_triggers_summarise_once(kit: Kit) -> None:
    sid = new_session(kit, A, Q1)

    def slow(name, payload):
        time.sleep(0.3)
        return _default(name, payload)

    kit.llm.script(SUMMARY, slow, slow)
    out: list = []
    threads = [threading.Thread(target=lambda t=t: out.append(kit.services.summaries.summarize(sid, t)))
               for t in ("end", "new_session", "end")]
    for t in threads:
        t.start()
    for t in threads:
        t.join(20)
    assert len(kit.llm.calls_for(SUMMARY)) == 1 and kit.count(SessionSummary) == 1
    assert {r.status for r in out} == {"done"} and len({r.covered_through_request_id for r in out}) == 1


def test_sum20_repeated_end_does_not_summarise_again(kit: Kit) -> None:
    sid = new_session(kit, A, Q1)
    first = kit.services.chat.end(A, sid)
    second = kit.services.chat.end(A, sid)
    assert first == second and len(kit.llm.calls_for(SUMMARY)) == 1


def test_sum21_retries_then_succeeds(kit: Kit) -> None:
    sid = new_session(kit, A, Q1)
    kit.llm.fail_next(SUMMARY, Fail.TIMEOUT, times=2)
    result = kit.services.chat.end(A, sid)
    assert result.status == "done" and result.attempts == 3


def test_sum21_fails_after_three_attempts_and_stays_listed(kit: Kit) -> None:
    sid = new_session(kit, A, Q1)
    kit.llm.fail_next(SUMMARY, Fail.TIMEOUT, times=3)
    result = kit.services.chat.end(A, sid)
    assert result.status == "failed" and result.attempts == 3
    (view,) = kit.services.history.list_sessions(A)
    assert view.session_id == sid and view.summary_label == "pending"


def test_sum21_rate_limit_stops_at_once_and_retries_after_the_cool_down(kit: Kit) -> None:
    """A provider 429: no quick retries (they would fail too and eat chat's quota). The job stays pending
    with a cool-down, the sweeper leaves it alone until then, and then finishes it without anyone acting."""
    sid = new_session(kit, A, Q1)
    kit.llm.fail_next(SUMMARY, Fail.RATE_LIMIT, times=1)
    result = kit.services.chat.end(A, sid)
    assert result.status == "pending" and result.attempts == 1
    assert len(kit.llm.calls_for(SUMMARY)) == 1
    (view,) = kit.services.history.list_sessions(A)
    assert view.summary_label == "pending"
    row = summary_row(kit, sid)
    cool = kit.settings.SUMMARY_RATE_LIMIT_COOLDOWN_MIN
    assert row.lease_token is None and timedelta(minutes=cool - 1) < row.lease_until - utcnow() <= timedelta(minutes=cool)

    started = time.monotonic()
    assert kit.services.chat.end(A, sid).status == "pending"  # ending again during the cool-down returns at once
    assert time.monotonic() - started < 2 and len(kit.llm.calls_for(SUMMARY)) == 1
    assert kit.services.jobs.sweep() == []  # not before the cool-down

    with freeze_time(utcnow() + timedelta(minutes=cool + 1)):
        assert kit.services.jobs.sweep() == [sid]
        kit.services.jobs.wait()
    assert summary_row(kit, sid).status == "done"


def test_sum21_rate_limit_honours_a_longer_retry_after(kit: Kit, monkeypatch) -> None:
    from tests.support import stub_llm

    real = stub_llm.StubLLMRateLimited.__init__
    monkeypatch.setattr(stub_llm.StubLLMRateLimited, "__init__",
                        lambda self, retry_after_s=0.0: real(self, retry_after_s=3 * 3600.0))  # provider: 3 hours
    sid = new_session(kit, A, Q1)
    kit.llm.fail_next(SUMMARY, Fail.RATE_LIMIT, times=1)
    kit.services.chat.end(A, sid)
    wait = summary_row(kit, sid).lease_until - utcnow()
    assert timedelta(hours=2, minutes=59) < wait <= timedelta(hours=3)


def test_sum21_rate_limit_gives_up_on_a_long_quiet_session(kit: Kit) -> None:
    sid = new_session(kit, A, Q1)
    quiet = kit.settings.SUMMARY_RATE_LIMIT_GIVE_UP_H + 1
    with kit.store.sessions.begin() as db:
        db.execute(update(ChatSession).where(ChatSession.session_id == sid).values(
            last_activity_at=utcnow() - timedelta(hours=quiet)))
    kit.llm.fail_next(SUMMARY, Fail.RATE_LIMIT, times=1)
    result = kit.services.chat.end(A, sid)
    assert result.status == "failed" and result.attempts == 1
    assert kit.services.jobs.retry_failed() == [sid]  # the admin retry still brings it back
    kit.services.jobs.wait()
    assert summary_row(kit, sid).status == "done"


def test_sum22_admin_retry_recovers_failed_summaries(kit: Kit) -> None:
    sid = new_session(kit, A, Q1)
    kit.llm.fail_next(SUMMARY, Fail.TIMEOUT, times=3)
    assert kit.services.chat.end(A, sid).status == "failed"
    assert kit.services.jobs.retry_failed() == [sid]
    kit.services.jobs.wait()
    assert summary_row(kit, sid).status == "done"


def test_sum23_pending_job_is_picked_up_after_a_restart(make) -> None:
    kit = make()
    sid = new_session(kit, A, Q1)
    kit.services.summaries.mark_pending(sid, "new_session")
    with kit.store.sessions.begin() as db:  # the process died while summarising
        db.execute(update(SessionSummary).where(SessionSummary.session_id == sid).values(
            lease_token="dead-process", lease_until=utcnow() + timedelta(minutes=1)))
    assert kit.services.jobs.sweep() == []  # lease still valid: not taken over yet
    with kit.store.sessions.begin() as db:
        db.execute(update(SessionSummary).where(SessionSummary.session_id == sid).values(
            lease_until=utcnow() - timedelta(seconds=1)))
    kit.services.jobs.stop()
    cp.close_checkpointers()
    ce.dispose_engines()

    again = make()
    again.services.start()
    again.services.jobs.wait()
    again.services.stop()
    row = summary_row(again, sid)
    assert row.status == "done" and row.trigger == "new_session"



def test_start_refuses_an_unmigrated_context_store(kit) -> None:
    from nl2sql_api.db.migrate import SchemaNotCurrentError, downgrade, upgrade

    with kit.store.sessions() as db:
        engine = db.get_bind()
    downgrade(engine, "0001")
    try:
        with pytest.raises(SchemaNotCurrentError, match="alembic upgrade head"):
            kit.services.start()
    finally:
        upgrade(engine)

# ---------------------------------------------------------------------- accuracy (SUM-31 – SUM-34)


def _summary(**over) -> dict:
    base = {"summary_text": "The user looked at agreement prices.", "questions": [], "objects_used": [],
            "metrics": [], "key_findings": [], "files": [], "not_documented_requests": [], "clarifications": []}
    return {**base, **over}


def test_sum31_invented_numbers_are_rejected(kit: Kit) -> None:
    sid = new_session(kit, A, Q1)  # answers: "3 products are priced."
    kit.llm.script(SUMMARY, _summary(summary_text="Revenue reached 1,234,567.89 last year."),
                   _summary(summary_text="Agreement 0000012345 prices 3 products."))
    result = kit.services.chat.end(A, sid)
    assert result.status == "done" and result.attempts == 2 and "1,234,567" not in result.summary_text


def test_sum32_invented_objects_are_rejected(kit: Kit) -> None:
    sid = new_session(kit, A, Q1)
    kit.llm.script(SUMMARY, _summary(summary_text="Prices came from dbo.vw_secret_margins."),
                   _summary(summary_text="Prices came from dbo.fact_agreement_item."))
    result = kit.services.chat.end(A, sid)
    assert result.attempts == 2 and "fact_agreement_item" in result.summary_text


def test_sum33_copied_result_rows_are_rejected(kit: Kit) -> None:
    rows = [[f"00000000000010{i:04d}", 10.5 + i] for i in range(8)]
    kit.mcp.script("execute_readonly_sql", query_ok(rows=rows))
    sid = new_session(kit, A, Q1)
    copied = "Rows: " + "; ".join(f"{p} {v}" for p, v in rows)
    kit.llm.script(SUMMARY, _summary(summary_text=copied), _summary(summary_text="Eight products are priced."))
    result = kit.services.chat.end(A, sid)
    assert result.attempts == 2 and result.summary_text == "Eight products are priced."


def test_sum34_not_documented_requests_are_captured(kit: Kit) -> None:
    kit.mcp.script("resolve_ontology", resolve_ok(status="not_documented", not_documented=["churn rate"]))
    q11 = "What is the customer churn rate?"
    sid = new_session(kit, A, q11)
    kit.services.chat.end(A, sid)  # the stub's summary lists no NOT_DOCUMENTED request: the log fills it in
    row = summary_row(kit, sid)
    assert [d["request"] for d in row.not_documented_requests] == [q11]
    (backlog,) = kit.rows(OntologyBacklog)
    assert backlog.requested_concept == "churn rate" and backlog.session_id == sid
