"""Chat turns: one at a time per session (CM-30, CM-31), owner-checked, through the workflow.

The lock is a lease on the session row, taken with an atomic UPDATE (works the same on SQLite and Azure SQL,
and across app instances) and released in ``finally``, so a failed turn or a dropped client frees the
session at once; if the process dies, the lease expires after ``SESSION_LOCK_TTL_S``. A transaction held for
the whole turn (the plan's first idea) would block the workflow's own writes on SQLite.
"""
from __future__ import annotations

import uuid
from contextlib import contextmanager
from datetime import timedelta
from typing import Callable, Iterator

from sqlalchemy import or_, update
from sqlalchemy.orm import Session, sessionmaker

from nl2sql_api.config import Settings
from nl2sql_api.db.session_models import ChatSession, utcnow
from nl2sql_api.graph.workflow import TurnOutcome, Workflow
from nl2sql_api.services.context_service import SummaryResult, SummaryService
from nl2sql_api.services.history_service import HistoryService, SessionNotFound


class SessionBusy(RuntimeError):
    """Another turn is running on this session (the API answers 409 Conflict)."""


class NothingToResume(RuntimeError):
    """The session is not waiting for a clarification or parameter answer."""


class ChatService:
    def __init__(self, settings: Settings, sessions: sessionmaker[Session], workflow: Workflow,
                 history: HistoryService, summaries: SummaryService) -> None:
        self.s = settings
        self.sessions = sessions
        self.workflow = workflow
        self.history = history
        self.summaries = summaries

    # ------------------------------------------------------------------ lock
    @contextmanager
    def session_lock(self, user_id: str, session_id: str) -> Iterator[None]:
        token, now = str(uuid.uuid4()), utcnow()
        with self.sessions.begin() as db:
            taken = db.execute(update(ChatSession).where(
                ChatSession.session_id == session_id, ChatSession.user_id == user_id,
                ChatSession.deleted_at.is_(None),
                or_(ChatSession.locked_until.is_(None), ChatSession.locked_until < now)).values(
                lock_token=token, locked_until=now + timedelta(seconds=self.s.SESSION_LOCK_TTL_S))).rowcount
        if taken != 1:
            self.history.check(user_id, session_id)  # SessionNotFound wins over busy: never reveal others' sessions
            raise SessionBusy(session_id)
        try:
            yield
        finally:
            with self.sessions.begin() as db:
                db.execute(update(ChatSession).where(ChatSession.session_id == session_id,
                                                     ChatSession.lock_token == token)
                           .values(lock_token=None, locked_until=None))

    # ------------------------------------------------------------------ turns
    def send(self, user_id: str, session_id: str, text: str, *, request_id: str | None = None,
             on_step: Callable[[str], None] | None = None) -> TurnOutcome:
        text = (text or "").strip()
        if not text:
            raise ValueError("empty message")
        with self.session_lock(user_id, session_id):
            return self.workflow.run_turn(session_id, user_id, text, request_id=request_id, on_step=on_step)

    def pending_question(self, user_id: str, session_id: str) -> dict | None:
        self.history.check(user_id, session_id)
        return self.workflow.pending(session_id, user_id)

    def resume(self, user_id: str, session_id: str, answer: str, *,
               on_step: Callable[[str], None] | None = None) -> TurnOutcome:
        with self.session_lock(user_id, session_id):
            if self.workflow.pending(session_id, user_id) is None:
                raise NothingToResume(session_id)
            return self.workflow.resume(session_id, user_id, answer, on_step=on_step)

    def end(self, user_id: str, session_id: str) -> SummaryResult | None:
        """Session end (API / UI button): synchronous; returns the final summary (SUM-01)."""
        with self.session_lock(user_id, session_id):
            return self.summaries.summarize(session_id, "end")


__all__ = ["ChatService", "NothingToResume", "SessionBusy", "SessionNotFound"]
