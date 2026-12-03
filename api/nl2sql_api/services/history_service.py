"""Sessions as the user sees them: create, list (with summary labels), read the turns, soft-delete, and find
an export file. Every read is owner-checked: another user's or a deleted session is ``SessionNotFound``
(the API answers 404 and never reveals that it exists; CM-02, CM-08).
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session, sessionmaker

from nl2sql_api.config import Settings
from nl2sql_api.db.session_models import (
    TITLE,
    ChatSession,
    ChatSessionLog,
    ContextSnapshot,
    ExportFile,
    SessionSummary,
    utcnow,
)


class SessionNotFound(LookupError):
    """Unknown, deleted or another user's session (or file). Deliberately one error for all three."""


@dataclass(frozen=True)
class SessionView:
    session_id: str
    title: str | None
    created_at: datetime
    last_activity_at: datetime
    turns: int
    summary_label: str  # final | provisional | pending | none
    summary_text: str | None


@dataclass(frozen=True)
class TurnView:
    request_id: str
    question: str
    answer: str | None
    intent: str | None
    status: str | None
    row_count: int | None
    created_at: datetime


def summary_label(turns: int, latest: str | None, summary: SessionSummary | None,
                  snapshot: ContextSnapshot | None) -> tuple[str, str | None]:
    """final: a done summary covers the last turn; pending: a summary is queued, running or failed;
    provisional: only a snapshot (or an older summary) exists; none: nothing yet (plan_ui.md)."""
    if summary is not None and summary.status == "done" and summary.covered_through_request_id == latest:
        return "final", summary.summary_text
    if summary is not None and summary.status in ("pending", "failed") and turns:
        return "pending", summary.summary_text or (snapshot.summary_text if snapshot else None)
    if snapshot is not None:
        return "provisional", snapshot.summary_text
    if summary is not None and summary.summary_text:
        return "provisional", summary.summary_text
    return "none", None


class HistoryService:
    def __init__(self, settings: Settings, sessions: sessionmaker[Session], *,
                 on_new_session: Callable[[str, str], Any] | None = None) -> None:
        self.s = settings
        self.sessions = sessions
        self.on_new_session = on_new_session  # SummaryJobs.on_new_session (background, never awaited)

    # ------------------------------------------------------------------ ownership
    @staticmethod
    def owned(db: Session, user_id: str, session_id: str) -> ChatSession:
        row = db.get(ChatSession, session_id)
        if row is None or row.user_id != user_id or row.deleted_at is not None:
            raise SessionNotFound(session_id)
        return row

    def check(self, user_id: str, session_id: str) -> None:
        with self.sessions() as db:
            self.owned(db, user_id, session_id)

    # ------------------------------------------------------------------ create / delete
    def create_session(self, user_id: str, title: str | None = None) -> SessionView:
        session_id = uuid.uuid4().hex
        with self.sessions.begin() as db:
            db.add(ChatSession(session_id=session_id, user_id=user_id, title=(title or None) and title[:TITLE]))
        if self.on_new_session is not None:  # SUM-04: summaries of the user's other sessions, in the background
            self.on_new_session(user_id, session_id)
        return self.get_session(user_id, session_id)

    def delete_session(self, user_id: str, session_id: str) -> None:
        with self.sessions.begin() as db:
            self.owned(db, user_id, session_id).deleted_at = utcnow()

    # ------------------------------------------------------------------ reads
    def _view(self, db: Session, row: ChatSession) -> SessionView:
        turns = db.scalar(select(func.count()).select_from(ChatSessionLog)
                          .where(ChatSessionLog.session_id == row.session_id)) or 0
        latest = db.scalar(select(ChatSessionLog.request_id).where(ChatSessionLog.session_id == row.session_id)
                           .order_by(ChatSessionLog.id.desc()).limit(1))
        summary = db.scalars(select(SessionSummary).where(SessionSummary.session_id == row.session_id)).first()
        snapshot = db.scalars(select(ContextSnapshot).where(ContextSnapshot.session_id == row.session_id)
                              .order_by(ContextSnapshot.version.desc()).limit(1)).first()
        label, text = summary_label(turns, latest, summary, snapshot)
        return SessionView(row.session_id, row.title, row.created_at, row.last_activity_at, turns, label, text)

    def get_session(self, user_id: str, session_id: str) -> SessionView:
        with self.sessions() as db:
            return self._view(db, self.owned(db, user_id, session_id))

    def list_sessions(self, user_id: str, query: str | None = None, limit: int = 50) -> list[SessionView]:
        """The user's sessions, most recent activity first; ``query`` searches titles and summaries."""
        with self.sessions() as db:
            stmt = select(ChatSession).where(ChatSession.user_id == user_id, ChatSession.deleted_at.is_(None))
            if query:
                like = f"%{query.strip()}%"
                stmt = stmt.outerjoin(SessionSummary, SessionSummary.session_id == ChatSession.session_id).where(
                    or_(ChatSession.title.ilike(like), SessionSummary.summary_text.ilike(like)))
            rows = db.scalars(stmt.order_by(ChatSession.last_activity_at.desc()).limit(limit)).all()
            return [self._view(db, r) for r in rows]

    def turns(self, user_id: str, session_id: str) -> list[TurnView]:
        """Every logged turn of the session, oldest first (the log is never compacted)."""
        with self.sessions() as db:
            self.owned(db, user_id, session_id)
            rows = db.scalars(select(ChatSessionLog).where(ChatSessionLog.session_id == session_id)
                              .order_by(ChatSessionLog.id)).all()
            return [TurnView(r.request_id, r.user_prompt, r.answer_text, r.intent, r.grounding_status, r.row_count,
                             r.created_at) for r in rows]

    def export_file(self, user_id: str, file_id: str) -> tuple[Path, ExportFile]:
        """The file behind ``/v1/exports/{file_id}``: owner-checked, never a client-supplied path (SEC-08)."""
        with self.sessions() as db:
            row = db.get(ExportFile, file_id)
            if row is None or row.user_id != user_id:
                raise SessionNotFound(file_id)
            self.owned(db, user_id, row.session_id)
            db.expunge(row)
        root = self.s.resolve(self.s.EXPORTS_DIR).resolve()
        path = (root / row.rel_path).resolve()
        if not path.is_relative_to(root) or not path.is_file():
            raise SessionNotFound(file_id)
        return path, row
