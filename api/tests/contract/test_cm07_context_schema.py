"""CM-07: the context-store schema created by ``alembic upgrade head`` matches the expected list (tables,
columns, lengths, nullability, keys, indexes). SQLite runs in every PR; the same assertions run on SQL Server
with ``MSSQL_CONTRACT_URL`` (env_azure). Without a server, the T-SQL the migration emits is checked offline."""
from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
from alembic.autogenerate import compare_metadata
from alembic.runtime.migration import MigrationContext
from sqlalchemy import create_engine, inspect
from sqlalchemy.engine import Engine

from nl2sql_api.config import PROJECT_ROOT
from nl2sql_api.db.context_engine import sqlite_engine
from nl2sql_api.db.migrate import SchemaNotCurrentError, check_schema_current, current_revision, downgrade, head_revision, upgrade
from nl2sql_api.db.session_models import Base

pytestmark = [pytest.mark.gate_pr]

# table -> column -> (kind, length, nullable). kind: str | text | json | int | bigint | smallint | dt | date | blob
S, T, J, I, B, SI, DT, D, BL = "str", "text", "json", "int", "bigint", "smallint", "dt", "date", "blob"
EXPECTED: dict[str, dict[str, tuple[str, int | None, bool]]] = {
    "chat_sessions": {"session_id": (S, 64, False), "user_id": (S, 128, False), "title": (S, 200, True),
                      "created_at": (DT, None, False), "last_activity_at": (DT, None, False), "deleted_at": (DT, None, True),
                      "lock_token": (S, 36, True), "locked_until": (DT, None, True)},
    "chat_session_log": {
        "id": (B, None, False), "user_id": (S, 128, False), "session_id": (S, 64, False), "title": (S, 200, True),
        "request_id": (S, 64, False), "user_prompt": (T, None, False), "intent": (S, 32, True),
        "grounding_status": (S, 32, True), "strategy": (S, 32, True), "objects_used": (J, None, True),
        "metrics_used": (J, None, True), "generated_sql": (T, None, True), "answer_text": (T, None, True),
        "result_ref": (S, 512, True), "dialect": (S, 16, True), "app_env": (S, 16, True),
        "validation_issues": (J, None, True), "attempt_count": (I, None, False), "row_count": (I, None, True),
        "as_of_date": (D, None, True), "latency_ms": (I, None, True), "created_at": (DT, None, False),
        "call_log": (J, None, True)},
    "session_summaries": {
        "id": (B, None, False), "user_id": (S, 128, False), "session_id": (S, 64, False), "title": (S, 200, True),
        "request_id": (S, 64, True), "summary_text": (T, None, True), "key_metrics_json": (J, None, True),
        "objects_used": (J, None, True), "not_documented_requests": (J, None, True), "clarifications": (J, None, True),
        "files_generated": (J, None, True), "status": (S, 16, False), "attempts": (I, None, False),
        "covered_through_request_id": (S, 64, True), "trigger": (S, 16, True), "created_at": (DT, None, False),
        "updated_at": (DT, None, False), "lease_token": (S, 36, True), "lease_until": (DT, None, True)},
    "context_snapshots": {
        "id": (B, None, False), "user_id": (S, 128, False), "session_id": (S, 64, False), "version": (I, None, False),
        "summary_text": (T, None, False), "tokens_before": (I, None, False), "tokens_after": (I, None, False),
        "covered_through_request_id": (S, 64, True), "created_at": (DT, None, False)},
    "api_audit_log": {"id": (B, None, False), "actor": (S, 160, False), "method": (S, 10, False), "path": (S, 512, False),
                      "status_code": (SI, None, False), "session_id": (S, 64, True), "created_at": (DT, None, False)},
    "answer_feedback": {"id": (B, None, False), "user_id": (S, 128, False), "session_id": (S, 64, False),
                        "request_id": (S, 64, False), "rating": (SI, None, False), "comment": (T, None, True),
                        "created_at": (DT, None, False)},
    "ontology_versions": {"id": (B, None, False), "revision": (S, 64, False), "filename": (T, None, False),
                          "markdown": (T, None, False), "uploaded_by": (T, None, False), "created_at": (DT, None, False),
                          "version": (T, None, True), "documents": (I, None, True), "status": (S, 16, False)},
    "ontology_backlog": {"id": (B, None, False), "session_id": (S, 64, False), "requested_concept": (T, None, False),
                         "reason": (T, None, True), "suggested_object": (S, 256, True), "created_at": (DT, None, False),
                         "status": (S, 16, False), "triage_note": (T, None, True), "triaged_by": (S, 160, True),
                         "updated_at": (DT, None, True)},
    "export_files": {"file_id": (S, 36, False), "user_id": (S, 128, False), "session_id": (S, 64, False),
                     "request_ids": (J, None, False), "format": (S, 8, False), "rel_path": (S, 512, False),
                     "created_at": (DT, None, False)},
    "lg_checkpoints": {"thread_id": (S, 64, False), "checkpoint_ns": (S, 255, False), "checkpoint_id": (S, 64, False),
                       "parent_checkpoint_id": (S, 64, True), "type": (S, 32, True), "checkpoint": (BL, None, False),
                       "metadata": (T, None, False), "created_at": (DT, None, False)},
    "lg_checkpoint_writes": {"thread_id": (S, 64, False), "checkpoint_ns": (S, 255, False), "checkpoint_id": (S, 64, False),
                             "task_id": (S, 64, False), "idx": (I, None, False), "task_path": (S, 255, False),
                             "channel": (S, 255, False), "type": (S, 32, True), "value": (BL, None, True)},
}
PRIMARY_KEYS = {"chat_sessions": ["session_id"], "export_files": ["file_id"],
                "lg_checkpoints": ["thread_id", "checkpoint_ns", "checkpoint_id"],
                "lg_checkpoint_writes": ["thread_id", "checkpoint_ns", "checkpoint_id", "task_id", "idx"]}
INDEXES = {
    "chat_sessions": {"ix_chat_sessions_user_id_last_activity_at": ["user_id", "last_activity_at"]},
    "chat_session_log": {"ix_chat_session_log_user_id": ["user_id"],
                         "ix_chat_session_log_session_id_created_at": ["session_id", "created_at"]},
    "session_summaries": {"ix_session_summaries_user_id_updated_at": ["user_id", "updated_at"]},
    "api_audit_log": {"ix_api_audit_log_actor_created_at": ["actor", "created_at"], "ix_api_audit_log_created_at": ["created_at"]},
    "ontology_backlog": {"ix_ontology_backlog_session_id": ["session_id"]},
    "export_files": {"ix_export_files_user_id": ["user_id"]},
}
UNIQUES = {"ontology_versions": [["revision"]], "chat_session_log": [["request_id"]], "session_summaries": [["session_id"]],
           "context_snapshots": [["session_id", "version"]], "answer_feedback": [["user_id", "request_id"]]}


def _kind(t) -> tuple[str, int | None]:
    name = type(t).__name__.upper()
    text = str(t).upper()
    length = getattr(t, "length", None)
    if "JSON" in name:
        return J, None
    if "BLOB" in name or "BINARY" in name or "IMAGE" in name:
        return BL, None
    if "DATETIME" in name or "TIMESTAMP" in name:
        return DT, None
    if name == "DATE":
        return D, None
    if "BIGINT" in name:
        return B, None
    if "SMALLINT" in name:
        return SI, None
    if "INT" in name:
        return I, None
    if "TEXT" in name or (("CHAR" in name) and (length is None or length == "max" or length == -1)) or text.endswith("(MAX)"):
        return T, None
    if "CHAR" in name:
        return S, length
    return name, length


def assert_schema(engine: Engine) -> None:
    insp = inspect(engine)
    assert set(insp.get_table_names()) - {"alembic_version"} == set(EXPECTED)
    for table, cols in EXPECTED.items():
        got = {c["name"]: c for c in insp.get_columns(table)}
        assert list(got) == list(cols), table  # same columns, same order
        for name, (kind, length, nullable) in cols.items():
            k, n = _kind(got[name]["type"])
            if kind == B and k == I and engine.dialect.name == "sqlite":
                k = B  # BIGINT identity is INTEGER PRIMARY KEY on SQLite (only way to autoincrement)
            assert (k, n) == (kind, length), (table, name, got[name]["type"])
            assert got[name]["nullable"] == nullable, (table, name)
        pk = insp.get_pk_constraint(table)
        assert pk["name"] in (f"pk_{table}", None)  # SQLite does not report PK names
        assert pk["constrained_columns"] == PRIMARY_KEYS.get(table, ["id"])
        assert {i["name"]: i["column_names"] for i in insp.get_indexes(table) if not i.get("unique")} == INDEXES.get(table, {})
        uniques = sorted(u["column_names"] for u in insp.get_unique_constraints(table))
        assert uniques == sorted(UNIQUES.get(table, [])), table
    fks = {(t, tuple(fk["constrained_columns"]), fk["referred_table"]) for t in EXPECTED for fk in insp.get_foreign_keys(t)}
    assert fks == {(t, ("session_id",), "chat_sessions") for t in
                   ("chat_session_log", "session_summaries", "context_snapshots", "answer_feedback", "ontology_backlog",
                    "export_files")}


@pytest.fixture
def sqlite_db(tmp_path: Path) -> Engine:
    engine = sqlite_engine(tmp_path / "context.sqlite")
    upgrade(engine)
    return engine


@pytest.mark.env_local
def test_sqlite_schema_matches_expected(sqlite_db: Engine) -> None:
    assert current_revision(sqlite_db) == head_revision()
    assert_schema(sqlite_db)


@pytest.mark.env_local
def test_models_and_migrations_agree(sqlite_db: Engine) -> None:
    with sqlite_db.connect() as conn:
        diff = compare_metadata(MigrationContext.configure(conn, opts={"compare_type": True}), Base.metadata)
    assert diff == []


@pytest.mark.env_local
def test_downgrade_and_upgrade_again(sqlite_db: Engine) -> None:
    downgrade(sqlite_db, "base")
    assert set(inspect(sqlite_db).get_table_names()) == {"alembic_version"}
    with pytest.raises(SchemaNotCurrentError, match="alembic upgrade head"):
        check_schema_current(sqlite_db)
    upgrade(sqlite_db)
    check_schema_current(sqlite_db)


@pytest.mark.env_local
def test_check_constraints_are_enforced(sqlite_db: Engine) -> None:
    from sqlalchemy.exc import IntegrityError

    with sqlite_db.begin() as c:
        c.exec_driver_sql("INSERT INTO chat_sessions (session_id, user_id, created_at, last_activity_at) "
                          "VALUES ('s1', 'u1', '2026-12-03 00:00:00', '2026-12-03 00:00:00')")
    bad = [
        "INSERT INTO session_summaries (user_id, session_id, status, attempts, created_at, updated_at) "
        "VALUES ('u1', 's1', 'bogus', 0, '2026-12-03', '2026-12-03')",
        "INSERT INTO answer_feedback (user_id, session_id, request_id, rating, created_at) VALUES ('u1', 's1', 'r', 5, '2026-12-03')",
        "INSERT INTO export_files (file_id, user_id, session_id, request_ids, format, rel_path, created_at) "
        "VALUES ('f', 'u1', 's1', '[]', 'exe', 'x', '2026-12-03')",
        "INSERT INTO chat_session_log (user_id, session_id, request_id, user_prompt, attempt_count, created_at) "
        "VALUES ('u1', 'no-such-session', 'r1', 'q', 0, '2026-12-03')",  # foreign key
    ]
    for sql in bad:
        with pytest.raises(IntegrityError), sqlite_db.begin() as c:
            c.exec_driver_sql(sql)


@pytest.mark.env_local
def test_offline_tsql_uses_modern_sql_server_types() -> None:
    """What `alembic upgrade head` would run on Azure SQL: no deprecated NTEXT/IMAGE, UTC offsets, quoted names."""
    out = subprocess.run([sys.executable, "-m", "alembic", "-x", "url=mssql+pyodbc://", "upgrade", "head", "--sql"],
                         cwd=PROJECT_ROOT, capture_output=True, text=True, check=True).stdout
    assert not re.search(r"\b(NTEXT|IMAGE|TEXT)\b", out)
    assert "NVARCHAR(max)" in out and "VARBINARY(max)" in out and "DATETIMEOFFSET" in out
    assert "[trigger] VARCHAR(16)" in out and "BIGINT NOT NULL IDENTITY" in out
    assert re.search(r"as_of_date DATE NULL", out)


@pytest.mark.env_azure
@pytest.mark.gate_rel
def test_sql_server_schema_matches_expected() -> None:
    url = os.environ.get("MSSQL_CONTRACT_URL")
    if not url:
        pytest.skip("MSSQL_CONTRACT_URL not set: SQL Server leg of CM-07 is unverified (no SQL Server available)")
    engine = create_engine(url)
    check_schema_current(engine)
    assert_schema(engine)
