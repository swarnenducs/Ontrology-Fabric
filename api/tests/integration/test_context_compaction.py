"""Context budget and compaction through the real workflow (validation_plan.md CM-10 – CM-13, CM-17, CM-18,
CM-20; plan.md §9.4). History is seeded straight into the checkpoint with exact token counts."""
from __future__ import annotations

import logging

import pytest
import tiktoken
from langchain_core.messages import AIMessage, HumanMessage

from nl2sql_api.db import checkpointer as cp
from nl2sql_api.db import context_engine as ce
from nl2sql_api.db.session_models import ChatSessionLog, ContextSnapshot
from nl2sql_api.graph.workflow import Workflow
from tests.support.stub_llm import Fail
from tests.support.workflow_kit import NEEDS_CLARIFICATION, Q1, SESSION, USER, Kit, make_kit

pytestmark = [pytest.mark.env_local, pytest.mark.gate_pr]

ENC = tiktoken.get_encoding("o200k_base")  # LLM_CHAT_MODEL is unset in the tests


def tokens(text: str) -> int:
    return len(ENC.encode(text))


def text(n: int, word: str = "price") -> str:
    """A text of exactly ``n`` tokens."""
    out = " ".join([word] * n)
    assert tokens(out) == n
    return out


def reference(summary: str, messages) -> int:
    return tokens(summary) + sum(tokens(m.content) for m in messages)


@pytest.fixture
def make(local_settings):
    def build(**overrides) -> Kit:
        return make_kit(local_settings.model_copy(update=overrides))
    yield build
    cp.close_checkpointers()
    ce.dispose_engines()


def seed(kit: Kit, sizes: list[tuple[int, int]]) -> list[str]:
    """Put finished turns (question tokens, answer tokens) into the session's checkpoint."""
    msgs, ids = [], []
    for i, (q, a) in enumerate(sizes):
        rid = f"seed{i}"
        ids.append(rid)
        msgs += [HumanMessage(text(q), id=f"{rid}:q", additional_kwargs={"request_id": rid}),
                 AIMessage(text(a, "rows"), id=f"{rid}:a", additional_kwargs={"request_id": rid})]
    kit.workflow.graph.update_state(Workflow.config(SESSION, USER), {"messages": msgs}, as_node="log_turn")
    return ids


def history_sent(kit: Kit) -> list[int]:
    """Tokens of the history (summary + turns) in every prompt call that carries one."""
    out = []
    for c in kit.llm.calls:
        p = c.payload
        if "recent_turns" in p:
            out.append(tokens(p["running_summary"]) + sum(tokens(t["content"]) for t in p["recent_turns"]))
        elif "previous_summary" in p:
            out.append(tokens(p["previous_summary"]) + sum(tokens(t["content"]) for t in p["turns"]))
    return out


# ---------------------------------------------------------------------- CM-10


def test_cm10_token_count_matches_tiktoken(make) -> None:
    kit = make()
    kit.ask(Q1)
    kit.ask("And for agreement 0000099999?")
    before = kit.state()
    kit.ask("Which product is the most expensive?")
    assert kit.state()["context_tokens"] == reference(before.get("running_summary", ""), before["messages"])


# ---------------------------------------------------------------------- CM-11


@pytest.mark.parametrize("total, compacts", [(1499, False), (1500, False), (1501, True)])
def test_cm11_compaction_triggers_strictly_above_the_threshold(make, total: int, compacts: bool) -> None:
    kit = make(CONTEXT_MAX_TOKENS=2000, CONTEXT_COMPACT_AT=0.75, CONTEXT_KEEP_TURNS=2)
    seed(kit, [(100, 200)] * 4 + [(100, total - 1300)])
    kit.ask(Q1)
    assert len(kit.llm.calls_for("CONTEXT_COMPACTION_PROMPT")) == int(compacts)
    assert kit.count(ContextSnapshot) == int(compacts)
    if not compacts:
        assert kit.state()["context_tokens"] == total


# ---------------------------------------------------------------------- CM-12


def test_cm12_budget_holds_over_30_turns(make) -> None:
    kit = make(CONTEXT_MAX_TOKENS=400, CONTEXT_COMPACT_AT=0.75, CONTEXT_KEEP_TURNS=2)
    long_answer = text(90, "price")
    kit.llm.script("ANSWER_SYNTHESIS_PROMPT", *[{"answer": long_answer}] * 30)
    for i in range(30):
        assert kit.ask(f"Question {i}: what is the agreement price for product {i}?").status == "answered"
    sent = history_sent(kit)
    assert len(sent) > 60 and max(sent) <= 400, max(sent)
    assert kit.state()["compaction_count"] >= 5


# ---------------------------------------------------------------------- CM-13


def test_cm13_last_turns_are_kept_verbatim(make) -> None:
    kit = make(CONTEXT_MAX_TOKENS=2000, CONTEXT_KEEP_TURNS=2)
    ids = seed(kit, [(300, 300)] * 5)
    before = {m.id: (type(m), m.content) for m in kit.state()["messages"]}
    kit.ask(Q1)
    after = kit.state()["messages"]
    kept = [m for m in after if m.additional_kwargs["request_id"] in ids[-2:]]
    assert [(m.id, type(m), m.content) for m in kept] == [(i, *before[i]) for i in
                                                          (f"{r}:{s}" for r in ids[-2:] for s in "qa")]
    assert not any(m.additional_kwargs["request_id"] in ids[:3] for m in after)  # older turns folded
    assert kit.state()["running_summary"].startswith("Earlier:")


# ---------------------------------------------------------------------- CM-17


def test_cm17_no_compaction_while_paused_at_clarify(make) -> None:
    kit = make(CONTEXT_MAX_TOKENS=2000, CONTEXT_COMPACT_AT=0.75, CONTEXT_KEEP_TURNS=2)
    seed(kit, [(100, 250)] * 4)  # 1400 tokens: below the threshold at the start of the next turn
    kit.llm.script("GROUNDING_PROMPT", NEEDS_CLARIFICATION)
    out = kit.ask(text(200, "pricing") + "?")
    assert out.status == "needs_input"
    paused = kit.state()
    assert reference("", paused["messages"]) > 1500  # above the threshold while paused
    assert kit.count(ContextSnapshot) == 0
    assert kit.answer("agreement price").status == "answered"
    assert kit.count(ContextSnapshot) == 0  # resuming continues the turn; it does not compact
    kit.ask("next question")
    assert kit.count(ContextSnapshot) == 1


# ---------------------------------------------------------------------- CM-18


def test_cm18_one_snapshot_per_compaction(make) -> None:
    keep = 1
    kit = make(CONTEXT_MAX_TOKENS=600, CONTEXT_COMPACT_AT=0.75, CONTEXT_KEEP_TURNS=keep)
    kit.llm.script("ANSWER_SYNTHESIS_PROMPT", *[{"answer": text(150, "margin")}] * 12)
    compacted_at = []
    for i in range(12):
        before = kit.state().get("compaction_count") or 0
        kit.ask(f"Question {i}")
        if (kit.state().get("compaction_count") or 0) > before:
            compacted_at.append(i)
    snaps = sorted(kit.rows(ContextSnapshot), key=lambda s: s.version)
    logged = [r.request_id for r in sorted(kit.rows(ChatSessionLog), key=lambda r: r.id)]
    assert len(snaps) == len(compacted_at) >= 3
    assert [s.version for s in snaps] == list(range(1, len(snaps) + 1))
    for snap, turn in zip(snaps, compacted_at):
        assert snap.tokens_after < snap.tokens_before
        assert snap.covered_through_request_id == logged[turn - keep - 1]  # last turn folded into the summary
        assert snap.session_id == SESSION and snap.user_id == USER


# ---------------------------------------------------------------------- CM-20


def test_cm20_compaction_failure_falls_back_to_truncation(make, caplog) -> None:
    kit = make(CONTEXT_MAX_TOKENS=2000, CONTEXT_COMPACT_AT=0.75, CONTEXT_KEEP_TURNS=2)
    ids = seed(kit, [(300, 400)] * 4)  # 2800 tokens: above the whole budget
    kit.llm.fail_next("CONTEXT_COMPACTION_PROMPT", Fail.TIMEOUT)
    with caplog.at_level(logging.ERROR, logger="nl2sql_api.graph.nodes"):
        out = kit.ask(Q1)
    assert out.status == "answered"
    assert any("context compaction failed" in r.message for r in caplog.records)
    state = kit.state()
    assert {f"{r}:{s}" for r in ids for s in "qa"} <= {m.id for m in state["messages"]}  # nothing lost
    assert state["compaction_failed"] is True and kit.count(ContextSnapshot) == 0
    assert max(history_sent(kit)) <= 2000  # this turn was truncated to the budget
    kit.ask("next question")
    assert len(kit.llm.calls_for("CONTEXT_COMPACTION_PROMPT")) == 2 and kit.count(ContextSnapshot) == 1
    assert kit.state()["compaction_failed"] is False


# ---------------------------------------------------------------------- results survive compaction (CM-16, local part)


def test_turn_results_survive_compaction(make) -> None:
    kit = make(CONTEXT_MAX_TOKENS=600, CONTEXT_KEEP_TURNS=1)
    kit.llm.script("ANSWER_SYNTHESIS_PROMPT", *[{"answer": text(200, "price")}] * 5)
    first = kit.ask(Q1)
    for i in range(4):
        kit.ask(f"Question {i}")
    assert kit.state()["compaction_count"] >= 1
    assert first.request_id not in {m.additional_kwargs["request_id"] for m in kit.state()["messages"]}
    out = kit.ask("Export the results of my first question to PDF")
    assert out.status == "exported"
    (call,) = kit.mcp.calls_to("generate_pdf_report")
    assert call["results"][0]["request_id"] == first.request_id and len(call["results"][0]["rows"]) == 3
