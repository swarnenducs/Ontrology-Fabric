"""Chat turns: one at a time per session (CM-30, CM-31), owner-checked, through the workflow.

The lock is a lease on the session row, taken with an atomic UPDATE (works the same on SQLite and Azure SQL,
and across app instances) and released in ``finally``, so a failed turn or a dropped client frees the
session at once; if the process dies, the lease expires after ``SESSION_LOCK_TTL_S``. A transaction held for
the whole turn (the plan's first idea) would block the workflow's own writes on SQLite.
"""
from __future__ import annotations

import threading
import uuid
from contextlib import contextmanager
from datetime import timedelta
from typing import Callable, Iterator

from sqlalchemy import func, or_, select, update
from sqlalchemy.orm import Session, sessionmaker

from nl2sql_api.config import Settings
from nl2sql_api.db.session_models import ChatSession, ContextSnapshot, utcnow
from nl2sql_api.graph.context import request_id_of, role_of, text_of
from nl2sql_api.graph.workflow import TurnOutcome, Workflow
from nl2sql_api.services.context_service import SummaryResult, SummaryService
from nl2sql_api.services.history_service import HistoryService, SessionNotFound


class SessionBusy(RuntimeError):
    """Another turn is running on this session (the API answers 409 Conflict)."""


class NothingToResume(RuntimeError):
    """The session is not waiting for a clarification or parameter answer."""


class RunningTurn:
    """A turn in progress on this API instance: ``stop`` asks it to end, ``done`` is set once it has."""

    def __init__(self) -> None:
        self.stop = threading.Event()
        self.done = threading.Event()


class ChatService:
    def __init__(self, settings: Settings, sessions: sessionmaker[Session], workflow: Workflow,
                 history: HistoryService, summaries: SummaryService) -> None:
        self.s = settings
        self.sessions = sessions
        self.workflow = workflow
        self.history = history
        self.summaries = summaries
        self._running: dict[str, RunningTurn] = {}
        self._running_lock = threading.Lock()

    # ------------------------------------------------------------------ stop
    def begin_turn(self, session_id: str) -> RunningTurn:
        """Register the turn that holds the session's lease (one per session, see ``acquire``)."""
        turn = RunningTurn()
        with self._running_lock:
            self._running[session_id] = turn
        return turn

    def end_turn(self, session_id: str, turn: RunningTurn) -> None:
        with self._running_lock:
            if self._running.get(session_id) is turn:
                del self._running[session_id]
        turn.done.set()

    def stop(self, user_id: str, session_id: str, wait_s: float = 30.0) -> bool:
        """Ask the session's running turn to stop and wait until it has (and the session is free again).

        The turn stops at its next step boundary: a model or database call already under way finishes
        first. False when no turn is running here (it already ended, or runs on another instance).
        """
        self.history.check(user_id, session_id)
        with self._running_lock:
            turn = self._running.get(session_id)
        if turn is None:
            return False
        turn.stop.set()
        turn.done.wait(wait_s)
        return True

    # ------------------------------------------------------------------ lock
    def acquire(self, user_id: str, session_id: str) -> str:
        """Take the session's lease or raise ``SessionNotFound`` / ``SessionBusy``. Pair with ``release``."""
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
        return token

    def release(self, session_id: str, token: str) -> None:
        with self.sessions.begin() as db:
            db.execute(update(ChatSession).where(ChatSession.session_id == session_id, ChatSession.lock_token == token)
                       .values(lock_token=None, locked_until=None))

    @contextmanager
    def session_lock(self, user_id: str, session_id: str) -> Iterator[None]:
        token = self.acquire(user_id, session_id)
        try:
            yield
        finally:
            self.release(session_id, token)

    # ------------------------------------------------------------------ turns
    def send(self, user_id: str, session_id: str, text: str, *, request_id: str | None = None,
             on_step: Callable[[str], None] | None = None) -> TurnOutcome:
        text = (text or "").strip()
        if not text:
            raise ValueError("empty message")
        with self.session_lock(user_id, session_id):
            return self.workflow.run_turn(session_id, user_id, text, request_id=request_id, on_step=on_step)

    def export(self, user_id: str, session_id: str, fmt: str, request_ids: list[str] | None = None) -> TurnOutcome:
        """``POST /exports``: the export branch of the workflow, chosen directly (no intent model), so the
        file is planned, rendered, stored and logged exactly as a chat export."""
        intent = {"pptx": "export_ppt", "pdf": "export_pdf"}[fmt]
        label = f"Export {'the selected results' if request_ids else 'the session results'} to {fmt.upper()}"
        with self.session_lock(user_id, session_id):
            return self.workflow.run_turn(session_id, user_id, label, forced_intent=intent,
                                          export_formats=[fmt], export_request_ids=request_ids)

    # ------------------------------------------------------------------ reads (checkpointer)
    def _state(self, user_id: str, session_id: str) -> dict:
        self.history.check(user_id, session_id)
        return self.workflow.graph.get_state(self.workflow.config(session_id, user_id)).values or {}

    def messages(self, user_id: str, session_id: str) -> dict:
        """``GET /messages``: the conversation as the checkpointer holds it (compacted turns are folded into
        ``running_summary``) and the question the session waits on, if any (for Resume)."""
        state = self._state(user_id, session_id)
        out = []
        for m in state.get("messages", []):
            item: dict = {"id": m.id, "role": role_of(m), "text": text_of(m), "request_id": request_id_of(m),
                          "payload": None}
            kwargs = getattr(m, "additional_kwargs", None) or {}
            if kwargs.get("answer_payload"):
                item["payload"] = kwargs["answer_payload"]
            out.append(item)
        return {"messages": out, "running_summary": state.get("running_summary") or None,
                "pending": self.workflow.pending(session_id, user_id)}

    def context_info(self, user_id: str, session_id: str) -> dict:
        """``GET /context``: what the UI's context meter shows (API-05)."""
        state = self._state(user_id, session_id)
        with self.sessions() as db:
            last = db.scalar(select(func.max(ContextSnapshot.created_at)).where(ContextSnapshot.session_id == session_id))
        return {"context_tokens": self.workflow.window_tokens(state), "budget_tokens": self.s.CONTEXT_MAX_TOKENS,
                "compact_at_tokens": self.s.compact_at_tokens, "compaction_count": int(state.get("compaction_count") or 0),
                "compaction_failed": bool(state.get("compaction_failed")), "last_snapshot_at": last}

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
