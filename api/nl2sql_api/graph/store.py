"""What the workflow writes to the context store (plan.md §9.3, §9.4): the turn log, context snapshots,
the ontology backlog and export files. Sessions, locks and summaries belong to the services
(``nl2sql_api/services``); the graph reaches the summary service through ``Deps.summaries``.
"""
from __future__ import annotations

from datetime import date
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from nl2sql_api.db.session_models import (
    ChatSession,
    ChatSessionLog,
    ContextSnapshot,
    ExportFile,
    OntologyBacklog,
    utcnow,
)

TITLE_MAX = 200


class SessionOwnerError(PermissionError):
    """The session belongs to another user (the API answers 404, never revealing it exists)."""


def _as_date(value: str | None) -> date | None:
    try:
        return date.fromisoformat(value[:10]) if value else None
    except ValueError:
        return None


class TurnStore:
    def __init__(self, sessions: sessionmaker[Session]) -> None:
        self.sessions = sessions

    # ------------------------------------------------------------------ session row
    def _session(self, db: Session, session_id: str, user_id: str, title: str | None) -> ChatSession:
        row = db.get(ChatSession, session_id)
        if row is None:
            row = ChatSession(session_id=session_id, user_id=user_id, title=(title or "")[:TITLE_MAX] or None)
            db.add(row)
            db.flush()
        elif row.user_id != user_id:
            raise SessionOwnerError(session_id)
        if row.title is None and title:
            row.title = title[:TITLE_MAX]
        row.last_activity_at = utcnow()
        return row

    # ------------------------------------------------------------------ turn log
    def log_turn(self, *, session_id: str, user_id: str, request_id: str, question: str, fields: dict[str, Any]) -> None:
        with self.sessions.begin() as db:
            session = self._session(db, session_id, user_id, question)
            db.add(ChatSessionLog(
                user_id=user_id, session_id=session_id, title=session.title, request_id=request_id,
                user_prompt=question, intent=fields.get("intent"), grounding_status=fields.get("grounding_status"),
                strategy=fields.get("strategy"), objects_used=fields.get("objects_used") or [],
                metrics_used=fields.get("metrics_used") or [], generated_sql=fields.get("sql"),
                answer_text=fields.get("answer"), result_ref=fields.get("result_ref"), dialect=fields.get("dialect"),
                app_env=fields.get("app_env"), validation_issues=fields.get("validation_issues") or [],
                attempt_count=fields.get("attempts") or 0, row_count=fields.get("row_count"),
                as_of_date=_as_date(fields.get("as_of")), latency_ms=fields.get("latency_ms"),
                call_log=list(fields.get("call_log") or [])))

    # ------------------------------------------------------------------ snapshots (CM-18)
    def save_snapshot(self, *, session_id: str, user_id: str, summary_text: str, tokens_before: int,
                      tokens_after: int, covered_through_request_id: str | None) -> int:
        with self.sessions.begin() as db:
            self._session(db, session_id, user_id, None)
            version = (db.scalar(select(func.max(ContextSnapshot.version))
                                 .where(ContextSnapshot.session_id == session_id)) or 0) + 1
            db.add(ContextSnapshot(user_id=user_id, session_id=session_id, version=version, summary_text=summary_text,
                                   tokens_before=tokens_before, tokens_after=tokens_after,
                                   covered_through_request_id=covered_through_request_id))
        return version

    # ------------------------------------------------------------------ backlog
    def add_backlog(self, *, session_id: str, user_id: str, items: list[tuple[str, str | None]]) -> None:
        if not items:
            return
        with self.sessions.begin() as db:
            self._session(db, session_id, user_id, None)
            for concept, reason in items:
                db.add(OntologyBacklog(session_id=session_id, requested_concept=concept, reason=reason))

    # ------------------------------------------------------------------ exports
    def save_export(self, *, file_id: str, session_id: str, user_id: str, request_ids: list[str], fmt: str,
                    rel_path: str) -> None:
        with self.sessions.begin() as db:
            self._session(db, session_id, user_id, None)
            db.add(ExportFile(file_id=file_id, user_id=user_id, session_id=session_id, request_ids=request_ids,
                              format=fmt, rel_path=rel_path))

    