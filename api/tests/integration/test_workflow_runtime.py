"""The workflow across process restarts and session boundaries (checkpointer from the factory, plan.md §9.2)."""
from __future__ import annotations

import pytest

from nl2sql_api.db import checkpointer as cp
from nl2sql_api.db import context_engine as ce
from nl2sql_api.db.session_models import ChatSessionLog
from nl2sql_api.graph.store import SessionOwnerError
from tests.support.workflow_kit import NEEDS_CLARIFICATION, Q1, SESSION, USER, make_kit

pytestmark = [pytest.mark.env_local, pytest.mark.gate_pr]


@pytest.fixture(autouse=True)
def _cleanup():
    yield
    cp.close_checkpointers()
    ce.dispose_engines()


def test_clarification_survives_a_restart(local_settings) -> None:
    kit = make_kit(local_settings)
    kit.llm.script("GROUNDING_PROMPT", NEEDS_CLARIFICATION)
    asked = kit.ask("What is the price on agreement 0000012345?")
    assert asked.status == "needs_input"
    cp.close_checkpointers()  # the process stops; the SQLite checkpoint stays on disk
    ce.dispose_engines()

    restarted = make_kit(local_settings)
    assert restarted.workflow.pending(SESSION, USER)["question"] == "Which price do you mean?"
    done = restarted.answer("agreement price")
    assert done.status == "answered" and done.request_id == asked.request_id
    assert restarted.mcp.calls_to("resolve_ontology")[0]["clarifications"] == [{"term": "price",
                                                                               "meaning": "agreement price"}]


def test_new_question_while_a_clarification_is_pending_starts_a_new_turn(local_settings) -> None:
    kit = make_kit(local_settings)
    kit.llm.script("GROUNDING_PROMPT", NEEDS_CLARIFICATION)
    asked = kit.ask("What is the price?")
    out = kit.ask(Q1)
    assert out.status == "answered" and out.request_id != asked.request_id
    assert kit.workflow.pending(SESSION, USER) is None
    assert [r.request_id for r in kit.rows(ChatSessionLog)] == [out.request_id]  # the abandoned turn is not logged


def test_turns_keep_their_own_request_ids(local_settings) -> None:
    kit = make_kit(local_settings)
    ids = [kit.ask(Q1).request_id for _ in range(3)]
    given = kit.ask(Q1, request_id="client-req-1").request_id
    assert len(set(ids)) == 3 and given == "client-req-1"
    assert sorted(r.request_id for r in kit.rows(ChatSessionLog)) == sorted([*ids, given])


def test_store_refuses_another_users_session(local_settings) -> None:
    kit = make_kit(local_settings)
    kit.ask(Q1)
    with pytest.raises(SessionOwnerError):
        kit.store.log_turn(session_id=SESSION, user_id="someone-else", request_id="x", question="q", fields={})
