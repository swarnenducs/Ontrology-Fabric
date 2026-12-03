"""Context engine, models, retry and checkpointer factory (nl2sql_api/db/). Nothing connects to Azure."""
from __future__ import annotations

import operator
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Annotated, TypedDict

import pytest
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.graph import END, START, StateGraph
from sqlalchemy import select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from nl2sql_api.config import Settings
from nl2sql_api.db import checkpointer as cp
from nl2sql_api.db import context_engine as ce
from nl2sql_api.db.migrate import upgrade
from nl2sql_api.db.session_models import ChatSession, ChatSessionLog

pytestmark = [pytest.mark.env_local, pytest.mark.gate_pr]


@pytest.fixture
def db(tmp_path: Path):
    engine = ce.sqlite_engine(tmp_path / "context.sqlite")
    upgrade(engine)
    return engine


# --------------------------------------------------------------------------- models


def test_timestamps_are_utc_aware(db) -> None:
    ist = timezone(timedelta(hours=5, minutes=30))
    with Session(db) as s, s.begin():
        s.add(ChatSession(session_id="s1", user_id="u1", created_at=datetime(2026, 12, 3, 10, 0, tzinfo=ist)))
    with Session(db) as s:
        row = s.get(ChatSession, "s1")
        assert row.created_at == datetime(2026, 12, 3, 4, 30, tzinfo=UTC) and row.created_at.tzinfo is UTC
        assert row.last_activity_at.tzinfo is UTC  # default utcnow()


def test_naive_datetimes_are_rejected(db) -> None:
    with pytest.raises(Exception, match="naive datetime"), Session(db) as s, s.begin():
        s.add(ChatSession(session_id="s1", user_id="u1", created_at=datetime(2026, 12, 3)))


def test_json_and_text_round_trip(db) -> None:
    with Session(db) as s, s.begin():
        s.add(ChatSession(session_id="s1", user_id="u1"))
        s.add(ChatSessionLog(user_id="u1", session_id="s1", request_id="r1", user_prompt="Preis für SKU 12345? ✓",
                             objects_used=["dbo.fact_claims"], validation_issues=[{"code": "X", "severity": "warning"}]))
    with Session(db) as s:
        row = s.scalars(select(ChatSessionLog)).one()
        assert row.user_prompt.endswith("✓") and row.objects_used == ["dbo.fact_claims"]
        assert row.validation_issues[0]["code"] == "X" and row.attempt_count == 0


# --------------------------------------------------------------------------- engines


def test_local_engine_is_cached_with_wal(tmp_path: Path, jwt_dev_secret: str) -> None:
    s = Settings(_env_file=None, APP_ENV="local", JWT_DEV_SECRET=jwt_dev_secret, CONTEXT_DB_PATH=tmp_path / "c.sqlite")
    engine = ce.get_context_engine(s)
    assert ce.get_context_engine(s) is engine
    with engine.connect() as conn:
        assert conn.exec_driver_sql("PRAGMA journal_mode").scalar() == "wal"
        assert conn.exec_driver_sql("PRAGMA foreign_keys").scalar() == 1
    ce.dispose_engines()


def test_azure_engine_offline(azure_settings: Settings) -> None:
    pytest.importorskip("pyodbc")
    odbc = ce.context_odbc_string(azure_settings)
    assert "Server=tcp:example.database.windows.net,1433" in odbc and "Database=context" in odbc
    assert "Encrypt=yes" in odbc and "ApplicationIntent" not in odbc  # the context store is read/write
    assert "PWD" not in odbc.upper()
    calls: list[str] = []
    cred = SimpleNamespace(get_token=lambda scope: calls.append(scope) or SimpleNamespace(token="tok"))
    engine = ce.azure_sql_engine(azure_settings, credential=cred)
    assert engine.dialect.name == "mssql" and engine.pool._recycle == ce.POOL_RECYCLE_S and engine.pool._pre_ping
    assert calls == []
    cparams: dict = {}
    engine.dialect.dispatch.do_connect(engine.dialect, None, [], cparams)
    assert calls == [ce.SQL_TOKEN_SCOPE] and cparams["attrs_before"][ce.SQL_COPT_SS_ACCESS_TOKEN] == ce._token_struct("tok")


@pytest.mark.parametrize("auth, cls", [("managed_identity", "ManagedIdentityCredential"),
                                       ("service_principal", "ClientSecretCredential"),
                                       ("interactive", "InteractiveBrowserCredential")])
def test_context_credential_per_auth_mode(azure_settings: Settings, auth: str, cls: str) -> None:
    s = azure_settings.model_copy(update={"CONTEXT_SQL_AUTH": auth, "CONTEXT_CLIENT_ID": "00000000-0000-0000-0000-000000000001",
                                          "AZURE_CLIENT_SECRET": __import__("pydantic").SecretStr("not-a-real-secret")})
    assert type(ce.context_credential(s)).__name__ == cls


# --------------------------------------------------------------------------- transient retry


def _db_error(message: str) -> OperationalError:
    return OperationalError("SELECT 1", {}, Exception(message))


def test_retry_on_transient_errors_only() -> None:
    sleeps: list[float] = []
    attempts = iter([_db_error("[08S01] Database 'x' is not currently available. (40613)"), _db_error("(40501) busy"), "ok"])

    def flaky():
        v = next(attempts)
        if isinstance(v, Exception):
            raise v
        return v

    assert ce.with_retry(flaky, sleep=sleeps.append) == "ok" and sleeps == [0.5, 1.0]
    with pytest.raises(OperationalError):
        ce.with_retry(lambda: (_ for _ in ()).throw(_db_error("syntax error near FROM")), sleep=sleeps.append)
    assert len(sleeps) == 2  # not retried
    with pytest.raises(OperationalError):
        ce.with_retry(lambda: (_ for _ in ()).throw(_db_error("(40613) unavailable")), attempts=2, sleep=sleeps.append)
    assert len(sleeps) == 3


# --------------------------------------------------------------------------- checkpointer factory


def test_local_checkpointer_is_sqlite_saver_in_its_own_file(tmp_path: Path, jwt_dev_secret: str) -> None:
    s = Settings(_env_file=None, APP_ENV="local", JWT_DEV_SECRET=jwt_dev_secret, CHECKPOINT_DB_PATH=tmp_path / "cp.sqlite",
                 CONTEXT_DB_PATH=tmp_path / "context.sqlite")
    saver = cp.get_checkpointer(s)
    assert isinstance(saver, SqliteSaver) and cp.get_checkpointer(s) is saver
    assert (tmp_path / "cp.sqlite").is_file() and not (tmp_path / "context.sqlite").exists()
    cp.close_checkpointers()


def test_azure_checkpointer_is_mssql_saver(azure_settings: Settings, monkeypatch: pytest.MonkeyPatch, db) -> None:
    monkeypatch.setattr(cp, "get_context_engine", lambda s: db)
    saver = cp.get_checkpointer(azure_settings)
    assert isinstance(saver, cp.MSSQLCheckpointSaver) and saver.engine is db
    cp.close_checkpointers()


class _State(TypedDict, total=False):
    turn_results: Annotated[list[dict], operator.add]


def test_checkpoint_size_guard(db) -> None:
    """CM-06 groundwork: references keep checkpoints small; rows would not."""
    saver = cp.MSSQLCheckpointSaver(db)

    def turn(state: _State) -> _State:
        return {"turn_results": [{"request_id": f"r{len(state.get('turn_results', []))}", "result_ref": "results/s1/r.parquet"}]}

    g = StateGraph(_State)
    g.add_node("turn", turn)
    g.add_edge(START, "turn")
    g.add_edge("turn", END)
    app = g.compile(checkpointer=saver)
    for _ in range(50):
        app.invoke({}, {"configurable": {"thread_id": "s1"}})
    assert 0 < cp.max_checkpoint_bytes(saver, "s1") < cp.MAX_CHECKPOINT_BYTES
    rows = {"turn_results": [{"rows": [[i, "x" * 20] for i in range(50_000)]}]}
    app.invoke(rows, {"configurable": {"thread_id": "s2"}})
    assert cp.max_checkpoint_bytes(saver, "s2") > cp.MAX_CHECKPOINT_BYTES  # the guard would catch raw rows
