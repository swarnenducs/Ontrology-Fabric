"""CM-05: checkpointer parity. The same suite runs on every backend and the results are compared.

Backends:
* ``sqlite``      SqliteSaver (local)
* ``mssql_sqlite`` MSSQLCheckpointSaver on a SQLite engine with the Alembic schema: the saver's logic,
                   in every PR
* ``mssql``       MSSQLCheckpointSaver on SQL Server (marker env_azure). Needs ``MSSQL_CONTRACT_URL``, a
                   SQLAlchemy URL of an empty test database at ``alembic upgrade head``; skipped otherwise,
                   so the T-SQL leg stays unverified until such a database is available.
"""
from __future__ import annotations

import operator
import os
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Annotated, Any, TypedDict

import pytest
from langgraph.checkpoint.base import BaseCheckpointSaver, empty_checkpoint
from langgraph.checkpoint.base.id import uuid6
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt
from sqlalchemy import create_engine, delete

from nl2sql_api.db.checkpointer import MSSQLCheckpointSaver, local_sqlite_saver
from nl2sql_api.db.context_engine import sqlite_engine
from nl2sql_api.db.migrate import upgrade
from nl2sql_api.db.session_models import LgCheckpoint, LgCheckpointWrite

pytestmark = [pytest.mark.gate_pr]

BACKENDS = [
    pytest.param("sqlite", marks=pytest.mark.env_local),
    pytest.param("mssql_sqlite", marks=pytest.mark.env_local),
    pytest.param("mssql", marks=[pytest.mark.env_azure, pytest.mark.gate_rel]),
]


def make_saver(kind: str, tmp: Path) -> tuple[BaseCheckpointSaver, Callable[[], BaseCheckpointSaver]]:
    """Return a saver and a factory that builds a *new* saver on the same storage (a process restart)."""
    if kind == "sqlite":
        path = tmp / "checkpoints.sqlite"
        return local_sqlite_saver(path), lambda: local_sqlite_saver(path)
    if kind == "mssql_sqlite":
        engine = sqlite_engine(tmp / "context.sqlite")
        upgrade(engine)
        return MSSQLCheckpointSaver(engine), lambda: MSSQLCheckpointSaver(sqlite_engine(tmp / "context.sqlite"))
    url = os.environ.get("MSSQL_CONTRACT_URL")
    if not url:
        pytest.skip("MSSQL_CONTRACT_URL not set: SQL Server leg of CM-05 is unverified (no SQL Server available)")
    engine = create_engine(url)
    with engine.begin() as conn:  # an empty test database is required; start every test clean
        conn.execute(delete(LgCheckpointWrite.__table__))
        conn.execute(delete(LgCheckpoint.__table__))
    return MSSQLCheckpointSaver(engine), lambda: MSSQLCheckpointSaver(create_engine(url))


@pytest.fixture(params=BACKENDS)
def backend(request, tmp_path: Path) -> Iterator[tuple[str, BaseCheckpointSaver, Callable[[], BaseCheckpointSaver]]]:
    saver, reopen = make_saver(request.param, tmp_path)
    yield request.param, saver, reopen
    conn = getattr(saver, "conn", None)
    if conn is not None:
        conn.close()


def cfg(thread: str, ns: str = "", cid: str | None = None) -> dict:
    c: dict[str, Any] = {"thread_id": thread, "checkpoint_ns": ns}
    if cid:
        c["checkpoint_id"] = cid
    return {"configurable": c}


def put(saver: BaseCheckpointSaver, thread: str, *, parent: str | None = None, ns: str = "", step: int = 0,
        source: str = "loop", extra: dict | None = None, values: dict | None = None) -> str:
    cp = empty_checkpoint()
    cp["id"] = str(uuid6())
    cp["channel_values"] = values or {"n": step}
    saver.put(cfg(thread, ns, parent), cp, {"source": source, "step": step, "parents": {}, **(extra or {})}, {})
    return cp["id"]


# --------------------------------------------------------------------------- put / get_tuple / list


def test_put_and_get_tuple(backend) -> None:
    _, s, _ = backend
    first = put(s, "t1", step=0, values={"msg": "héllo", "rows": [1, 2]})
    second = put(s, "t1", parent=first, step=1)
    latest = s.get_tuple(cfg("t1"))
    assert latest.config["configurable"]["checkpoint_id"] == second
    assert latest.parent_config["configurable"]["checkpoint_id"] == first
    assert latest.metadata["step"] == 1 and latest.metadata["source"] == "loop"
    exact = s.get_tuple(cfg("t1", cid=first))
    assert exact.checkpoint["channel_values"] == {"msg": "héllo", "rows": [1, 2]} and exact.parent_config is None
    assert s.get_tuple(cfg("missing")) is None
    assert s.get_tuple(cfg("t1", cid="nope")) is None


def test_namespaces_and_threads_are_isolated(backend) -> None:
    _, s, _ = backend
    a = put(s, "t1")
    b = put(s, "t1", ns="child:1")
    put(s, "t2")
    assert s.get_tuple(cfg("t1")).config["configurable"]["checkpoint_id"] == a
    assert s.get_tuple(cfg("t1", ns="child:1")).config["configurable"]["checkpoint_id"] == b
    assert {t.config["configurable"]["thread_id"] for t in s.list(cfg("t1"))} == {"t1"}
    assert len(list(s.list(None))) == 3


def test_list_order_limit_before(backend) -> None:
    _, s, _ = backend
    ids = []
    for step in range(4):
        ids.append(put(s, "t1", parent=ids[-1] if ids else None, step=step))
    listed = [t.config["configurable"]["checkpoint_id"] for t in s.list(cfg("t1"))]
    assert listed == ids[::-1]  # newest first
    assert [t.config["configurable"]["checkpoint_id"] for t in s.list(cfg("t1"), limit=2)] == ids[:1:-1]
    assert [t.config["configurable"]["checkpoint_id"] for t in s.list(cfg("t1"), before=cfg("t1", cid=ids[2]))] == ids[1::-1]


def test_list_metadata_filters(backend) -> None:
    _, s, _ = backend
    put(s, "t1", step=0, source="input", extra={"user": {"id": "u1"}, "flag": True})
    put(s, "t1", step=1, source="loop", extra={"user": {"id": "u2"}, "flag": False})
    put(s, "t1", step=2, source="loop", extra={"tags": ["a", "b"]})

    def steps(**f):
        return sorted(t.metadata["step"] for t in s.list(cfg("t1"), filter=f))

    assert steps(source="loop") == [1, 2]
    assert steps(source="loop", step=2) == [2]
    assert steps(**{"user.id": "u1"}) == [0]
    assert steps(flag=True) == [0]
    assert steps(flag=False) == [1]
    assert steps(tags=["a", "b"]) == [2]
    assert steps(flag=None) == [2]  # missing key matches None
    assert steps(step="1") == []  # a string never equals a number
    assert [t.metadata["step"] for t in s.list(cfg("t1"), filter={"source": "loop"}, limit=1)] == [2]
    with pytest.raises(ValueError, match="Invalid filter key"):
        list(s.list(cfg("t1"), filter={"x'); DROP TABLE x;--": 1}))


# --------------------------------------------------------------------------- writes


def test_pending_writes(backend) -> None:
    _, s, _ = backend
    cid = put(s, "t1")
    c = cfg("t1", cid=cid)
    s.put_writes(c, [("messages", "b"), ("answer", {"x": 1})], task_id="task-b", task_path="~1")
    s.put_writes(c, [("messages", "a")], task_id="task-a", task_path="~0")
    s.put_writes(c, [("messages", "ignored")], task_id="task-a", task_path="~0")  # same (task, idx): kept once
    writes = s.get_tuple(c).pending_writes
    assert writes == [("task-a", "messages", "a"), ("task-b", "messages", "b"), ("task-b", "answer", {"x": 1})]


def test_special_channel_writes_replace(backend) -> None:
    _, s, _ = backend
    cid = put(s, "t1")
    c = cfg("t1", cid=cid)
    s.put_writes(c, [("__error__", "first")], task_id="t")
    s.put_writes(c, [("__error__", "second")], task_id="t")
    assert s.get_tuple(c).pending_writes == [("t", "__error__", "second")]


def test_delete_thread(backend) -> None:
    _, s, _ = backend
    cid = put(s, "t1")
    s.put_writes(cfg("t1", cid=cid), [("messages", "x")], task_id="t")
    put(s, "t2")
    s.delete_thread("t1")
    assert s.get_tuple(cfg("t1")) is None and s.get_tuple(cfg("t2")) is not None


def test_next_version_is_monotonic(backend) -> None:
    _, s, _ = backend
    v1 = s.get_next_version(None, None)
    v2 = s.get_next_version(v1, None)
    assert v1 < v2 and v1.startswith("0" * 31 + "1.") and s.get_next_version(7, None).startswith("0" * 30 + "08.")


# --------------------------------------------------------------------------- a real graph: interrupt / resume / restart


class State(TypedDict, total=False):
    log: Annotated[list[str], operator.add]
    meaning: str


def build_graph(saver: BaseCheckpointSaver):
    def clarify(state: State) -> State:
        meaning = interrupt({"question": "Which price: agreement, list, base or realized?"})
        return {"log": [f"clarified:{meaning}"], "meaning": meaning}

    def answer(state: State) -> State:
        return {"log": [f"answered with {state['meaning']}"]}

    g = StateGraph(State)
    g.add_node("clarify", clarify)
    g.add_node("answer", answer)
    g.add_edge(START, "clarify")
    g.add_edge("clarify", "answer")
    g.add_edge("answer", END)
    return g.compile(checkpointer=saver)


def run_conversation(saver: BaseCheckpointSaver, reopen: Callable[[], BaseCheckpointSaver]) -> dict[str, Any]:
    c = {"configurable": {"thread_id": "session-1"}}
    first = build_graph(saver).invoke({"log": ["What's the price of SKU 12345?"]}, c)
    paused = build_graph(saver).get_state(c)
    after_restart = build_graph(reopen())  # new saver instance on the same storage
    resumed = after_restart.invoke(Command(resume="agreement price"), c)
    other = after_restart.invoke({"log": ["second session"]}, {"configurable": {"thread_id": "session-2"}})
    history = list(after_restart.get_state_history(c))
    return {
        "interrupt": [i.value for i in first["__interrupt__"]],
        "paused_next": paused.next,
        "resumed": resumed,
        "other_session_log": other["log"],
        "history_steps": [h.metadata["step"] for h in history],
        "history_sources": [h.metadata["source"] for h in history],
        "history_next": [h.next for h in history],
    }


def test_interrupt_resume_survives_restart(backend) -> None:
    _, s, reopen = backend
    out = run_conversation(s, reopen)
    assert out["interrupt"] == [{"question": "Which price: agreement, list, base or realized?"}]
    assert out["paused_next"] == ("clarify",)
    assert out["resumed"]["log"] == ["What's the price of SKU 12345?", "clarified:agreement price",
                                     "answered with agreement price"]
    assert out["other_session_log"] == ["second session"]  # sessions never share state


def test_backends_behave_identically(tmp_path: Path) -> None:
    """The scripted conversation gives the same observable results on both local backends."""
    results = {}
    for kind in ("sqlite", "mssql_sqlite"):
        saver, reopen = make_saver(kind, tmp_path / kind)
        results[kind] = run_conversation(saver, reopen)
    assert results["sqlite"] == results["mssql_sqlite"]
