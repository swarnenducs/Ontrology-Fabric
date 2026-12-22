"""Context-store models, portable across SQLite (local) and Azure SQL Database (plan.md §9.3).

Portability rules applied everywhere:
* every indexed string has an explicit length (SQL Server index keys <= 900 bytes; ids are ASCII
  ``VARCHAR``), free text is ``UnicodeText`` (``NVARCHAR(MAX)``), JSON is ``sa.JSON`` and is never queried
  with JSON operators;
* timestamps are timezone-aware UTC (``UTCDateTime``: ``DATETIMEOFFSET`` on SQL Server; SQLite stores no
  offset, so values are normalised to UTC on the way in and marked UTC on the way out);
* constraint and index names come from a naming convention, so both backends get identical names and
  Alembic batch mode (SQLite) can alter them;
* the schema is created only by Alembic (``migrations/``), never with ``create_all`` at runtime.

Tables beyond plan §9.3 (C6, C7): ``chat_sessions`` (ownership, soft delete, last activity) and
``export_files`` (owner-checked file id -> path). ``lg_checkpoints`` / ``lg_checkpoint_writes`` belong to
``MSSQLCheckpointSaver`` (§9.2) and live in the same migrations.
"""
from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Any

from sqlalchemy import (
    JSON,
    BigInteger,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    MetaData,
    SmallInteger,
    String,
    UnicodeText,
    UniqueConstraint,
    column,
    or_,
)
from sqlalchemy.dialects import mssql
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
from sqlalchemy.types import TypeDecorator

NAMING_CONVENTION = {
    "ix": "ix_%(table_name)s_%(column_0_N_name)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}

SESSION_ID = 64
REQUEST_ID = 64
USER_ID = 128
TITLE = 200
LEASE_TOKEN = 36  # uuid4

SUMMARY_STATUSES = ("pending", "done", "failed")
SUMMARY_TRIGGERS = ("end", "new_session", "idle")
EXPORT_FORMATS = ("pptx", "pdf")


def utcnow() -> datetime:
    return datetime.now(UTC)


class UTCDateTime(TypeDecorator[datetime]):
    """Timezone-aware UTC datetimes on every backend. Naive values are rejected (they are ambiguous)."""

    impl = DateTime(timezone=True)
    cache_ok = True

    def process_bind_param(self, value: datetime | None, dialect) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None:
            raise ValueError("naive datetime: store timezone-aware UTC values")
        value = value.astimezone(UTC)
        return value.replace(tzinfo=None) if dialect.name == "sqlite" else value

    def process_result_value(self, value: datetime | None, dialect) -> datetime | None:
        if value is None:
            return None
        return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _in(name: str, values: tuple[str, ...], *, nullable: bool = False):
    """CHECK expression built by SQLAlchemy, so reserved names (``trigger``) are quoted per dialect."""
    expr = column(name).in_(values)
    return or_(column(name).is_(None), expr) if nullable else expr


# BIGINT identity on SQL Server; SQLite autoincrement only works on INTEGER PRIMARY KEY.
BigId = BigInteger().with_variant(Integer, "sqlite")
# Pin the modern SQL Server types: without a live server SQLAlchemy would emit NTEXT / IMAGE / DATETIME.
LongText = UnicodeText().with_variant(mssql.NVARCHAR(None), "mssql")
Blob = LargeBinary().with_variant(mssql.VARBINARY("max"), "mssql")
DateOnly = Date().with_variant(mssql.DATE(), "mssql")
JsonText = JSON().with_variant(mssql.JSON(), "mssql")


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)
    type_annotation_map = {datetime: UTCDateTime(), dict[str, Any]: JsonText, list[Any]: JsonText}


# --------------------------------------------------------------------------- sessions & turns


class ChatSession(Base):
    """One conversation (= LangGraph thread_id). Source of truth for ownership checks (C6)."""

    __tablename__ = "chat_sessions"

    session_id: Mapped[str] = mapped_column(String(SESSION_ID), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(USER_ID))
    title: Mapped[str | None] = mapped_column(String(TITLE))
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    last_activity_at: Mapped[datetime] = mapped_column(default=utcnow)
    deleted_at: Mapped[datetime | None] = mapped_column()
    # One turn at a time (CM-30): a lease taken by an atomic UPDATE, released at the end of the turn and
    # expiring by itself if the process dies (revision 0002).
    lock_token: Mapped[str | None] = mapped_column(String(LEASE_TOKEN))
    locked_until: Mapped[datetime | None] = mapped_column()

    __table_args__ = (Index(None, "user_id", "last_activity_at"),)


class ChatSessionLog(Base):
    """One row per turn (plan §9.3)."""

    __tablename__ = "chat_session_log"

    id: Mapped[int] = mapped_column(BigId, primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(String(USER_ID), index=True)
    session_id: Mapped[str] = mapped_column(String(SESSION_ID), ForeignKey("chat_sessions.session_id"))
    title: Mapped[str | None] = mapped_column(String(TITLE))
    request_id: Mapped[str] = mapped_column(String(REQUEST_ID), unique=True)
    user_prompt: Mapped[str] = mapped_column(LongText)
    intent: Mapped[str | None] = mapped_column(String(32))
    grounding_status: Mapped[str | None] = mapped_column(String(32))
    strategy: Mapped[str | None] = mapped_column(String(32))
    objects_used: Mapped[list[Any] | None] = mapped_column(JsonText)
    metrics_used: Mapped[list[Any] | None] = mapped_column(JsonText)
    generated_sql: Mapped[str | None] = mapped_column(LongText)
    answer_text: Mapped[str | None] = mapped_column(LongText)
    result_ref: Mapped[str | None] = mapped_column(String(512))
    dialect: Mapped[str | None] = mapped_column(String(16))
    app_env: Mapped[str | None] = mapped_column(String(16))
    validation_issues: Mapped[list[Any] | None] = mapped_column(JsonText)
    attempt_count: Mapped[int] = mapped_column(Integer, default=0)
    row_count: Mapped[int | None] = mapped_column(Integer)
    as_of_date: Mapped[date | None] = mapped_column(DateOnly)
    latency_ms: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    # Underlying LLM/MCP calls for this turn (migration 0004); names + timings, never prompt/result bodies.
    call_log: Mapped[list[Any] | None] = mapped_column(JsonText)

    __table_args__ = (Index(None, "session_id", "created_at"),)


class SessionSummary(Base):
    """Final summary, one per session; idempotent on (session_id, covered_through_request_id) (§9.4)."""

    __tablename__ = "session_summaries"

    id: Mapped[int] = mapped_column(BigId, primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(String(USER_ID))
    session_id: Mapped[str] = mapped_column(String(SESSION_ID), ForeignKey("chat_sessions.session_id"), unique=True)
    title: Mapped[str | None] = mapped_column(String(TITLE))
    request_id: Mapped[str | None] = mapped_column(String(REQUEST_ID))
    summary_text: Mapped[str | None] = mapped_column(LongText)
    key_metrics_json: Mapped[list[Any] | None] = mapped_column(JsonText)
    objects_used: Mapped[list[Any] | None] = mapped_column(JsonText)
    not_documented_requests: Mapped[list[Any] | None] = mapped_column(JsonText)
    clarifications: Mapped[list[Any] | None] = mapped_column(JsonText)
    files_generated: Mapped[list[Any] | None] = mapped_column(JsonText)
    status: Mapped[str] = mapped_column(String(16), default="pending")
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    covered_through_request_id: Mapped[str | None] = mapped_column(String(REQUEST_ID))
    trigger: Mapped[str | None] = mapped_column(String(16))
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(default=utcnow, onupdate=utcnow)
    # One summariser at a time per session (SUM-20); an expired lease lets a restarted app take over (SUM-23).
    lease_token: Mapped[str | None] = mapped_column(String(LEASE_TOKEN))
    lease_until: Mapped[datetime | None] = mapped_column()

    __table_args__ = (
        Index(None, "user_id", "updated_at"),
        CheckConstraint(_in("status", SUMMARY_STATUSES), name="status"),
        CheckConstraint(_in("trigger", SUMMARY_TRIGGERS, nullable=True), name="trigger"),
    )


class ContextSnapshot(Base):
    """Rolling summary written by each compaction (§9.4)."""

    __tablename__ = "context_snapshots"

    id: Mapped[int] = mapped_column(BigId, primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(String(USER_ID))
    session_id: Mapped[str] = mapped_column(String(SESSION_ID), ForeignKey("chat_sessions.session_id"))
    version: Mapped[int] = mapped_column(Integer)
    summary_text: Mapped[str] = mapped_column(LongText)
    tokens_before: Mapped[int] = mapped_column(Integer)
    tokens_after: Mapped[int] = mapped_column(Integer)
    covered_through_request_id: Mapped[str | None] = mapped_column(String(REQUEST_ID))
    created_at: Mapped[datetime] = mapped_column(default=utcnow)

    __table_args__ = (UniqueConstraint("session_id", "version"),)


# --------------------------------------------------------------------------- audit, feedback, backlog, exports


class ApiAuditLog(Base):
    """Who called what (no request bodies)."""

    __tablename__ = "api_audit_log"

    id: Mapped[int] = mapped_column(BigId, primary_key=True, autoincrement=True)
    actor: Mapped[str] = mapped_column(String(USER_ID + 32))  # user_id or "admin-key:<key_id>"
    method: Mapped[str] = mapped_column(String(10))
    path: Mapped[str] = mapped_column(String(512))
    status_code: Mapped[int] = mapped_column(SmallInteger)
    session_id: Mapped[str | None] = mapped_column(String(SESSION_ID))  # no FK: the audit outlives sessions
    created_at: Mapped[datetime] = mapped_column(default=utcnow)

    __table_args__ = (Index(None, "actor", "created_at"), Index(None, "created_at"))


class AnswerFeedback(Base):
    """Thumbs up/down on an answer (plan_ui.md §5.4): rating +1 / -1."""

    __tablename__ = "answer_feedback"

    id: Mapped[int] = mapped_column(BigId, primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(String(USER_ID))
    session_id: Mapped[str] = mapped_column(String(SESSION_ID), ForeignKey("chat_sessions.session_id"))
    request_id: Mapped[str] = mapped_column(String(REQUEST_ID))
    rating: Mapped[int] = mapped_column(SmallInteger)
    comment: Mapped[str | None] = mapped_column(LongText)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)

    __table_args__ = (UniqueConstraint("user_id", "request_id"), CheckConstraint(column("rating").in_((-1, 1)), name="rating"))


class OntologyBacklog(Base):
    """A concept users asked for that the ontology does not document (from NOT_DOCUMENTED answers)."""

    __tablename__ = "ontology_backlog"

    id: Mapped[int] = mapped_column(BigId, primary_key=True, autoincrement=True)
    session_id: Mapped[str] = mapped_column(String(SESSION_ID), ForeignKey("chat_sessions.session_id"), index=True)
    requested_concept: Mapped[str] = mapped_column(LongText)
    reason: Mapped[str | None] = mapped_column(LongText)
    suggested_object: Mapped[str | None] = mapped_column(String(256))
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    # triage (PATCH /admin/backlog/{id}); migration 0003
    status: Mapped[str] = mapped_column(String(16), default="open", server_default="open")
    triage_note: Mapped[str | None] = mapped_column(LongText)
    triaged_by: Mapped[str | None] = mapped_column(String(USER_ID + 32))
    updated_at: Mapped[datetime | None] = mapped_column()


class ExportFile(Base):
    """Generated PPTX/PDF. Downloads resolve ``file_id`` -> ``rel_path`` after an owner check (C7)."""

    __tablename__ = "export_files"

    file_id: Mapped[str] = mapped_column(String(36), primary_key=True)  # UUID
    user_id: Mapped[str] = mapped_column(String(USER_ID), index=True)
    session_id: Mapped[str] = mapped_column(String(SESSION_ID), ForeignKey("chat_sessions.session_id"))
    request_ids: Mapped[list[Any]] = mapped_column(JsonText)
    format: Mapped[str] = mapped_column(String(8))
    rel_path: Mapped[str] = mapped_column(String(512))  # relative to EXPORTS_DIR, never from the client
    created_at: Mapped[datetime] = mapped_column(default=utcnow)

    __table_args__ = (CheckConstraint(_in("format", EXPORT_FORMATS), name="format"),)


# --------------------------------------------------------------------------- LangGraph checkpoints (azure saver)


class LgCheckpoint(Base):
    """``MSSQLCheckpointSaver`` checkpoints (§9.2), modelled on the SqliteSaver ``checkpoints`` table."""

    __tablename__ = "lg_checkpoints"

    thread_id: Mapped[str] = mapped_column(String(SESSION_ID), primary_key=True)
    checkpoint_ns: Mapped[str] = mapped_column(String(255), primary_key=True, default="")
    checkpoint_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    parent_checkpoint_id: Mapped[str | None] = mapped_column(String(64))
    type: Mapped[str | None] = mapped_column(String(32))
    checkpoint: Mapped[bytes] = mapped_column(Blob)
    metadata_: Mapped[str] = mapped_column("metadata", LongText)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)


class LgCheckpointWrite(Base):
    """``MSSQLCheckpointSaver`` pending writes, modelled on the SqliteSaver ``writes`` table."""

    __tablename__ = "lg_checkpoint_writes"

    thread_id: Mapped[str] = mapped_column(String(SESSION_ID), primary_key=True)
    checkpoint_ns: Mapped[str] = mapped_column(String(255), primary_key=True, default="")
    checkpoint_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    task_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    idx: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    task_path: Mapped[str] = mapped_column(String(255), default="")
    channel: Mapped[str] = mapped_column(String(255))
    type: Mapped[str | None] = mapped_column(String(32))
    value: Mapped[bytes | None] = mapped_column(Blob)


class OntologyVersion(Base):
    """Immutable source per submission. The live MCP revision identifies the active row."""

    __tablename__ = "ontology_versions"

    id: Mapped[int] = mapped_column(BigId, primary_key=True, autoincrement=True)
    revision: Mapped[str] = mapped_column(String(64), unique=True)
    filename: Mapped[str] = mapped_column(LongText)
    markdown: Mapped[str] = mapped_column(LongText)
    uploaded_by: Mapped[str] = mapped_column(LongText)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    version: Mapped[str | None] = mapped_column(LongText)
    documents: Mapped[int | None] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(16))
