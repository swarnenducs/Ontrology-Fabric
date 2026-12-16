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

    # ------------------------------------------------------------------ turn context (follow-ups)
    def _turn_context_dict(self, row: ChatSessionLog, *, ref: str) -> dict[str, Any]:
        status = row.grounding_status or (
            "answered" if row.answer_text and not (row.answer_text or "").startswith("NOT_DOCUMENTED") else "unknown")
        if row.answer_text and row.answer_text.startswith("NOT_DOCUMENTED"):
            status = "not_documented"
        return {
            "ref": ref,
            "request_id": row.request_id,
            "question": (row.user_prompt or "")[:200],
            "status": status,
            "intent": row.intent,
            "objects": list(row.objects_used or []),
            "metrics": list(row.metrics_used or []),
            "result": {
                "available": bool(row.result_ref),
                "row_count": row.row_count,
                "result_ref": row.result_ref,
            },
            "as_of": row.as_of_date.isoformat() if row.as_of_date else None,
            "sql": row.generated_sql,
            "answer": (row.answer_text or "")[:500],
        }

    def recent_turns_for_context(self, *, session_id: str, user_id: str, limit: int = 5) -> list[dict[str, Any]]:
        """Newest-first compact summaries (``T-1`` = most recent) for the intent router.

        Always tries to keep the latest turn that has a ``result_ref`` in the window so
        follow-ups like "explain the data" still see the data answer after several meta turns.
        """
        window = max(12, limit * 4)
        with self.sessions.begin() as db:
            self._session(db, session_id, user_id, None)
            rows = list(db.scalars(
                select(ChatSessionLog).where(ChatSessionLog.session_id == session_id)
                .order_by(ChatSessionLog.id.desc()).limit(window)).all())
        if not rows:
            return []
        selected: list[ChatSessionLog] = []
        newest_with_result = next((r for r in rows if r.result_ref), None)
        for row in rows:
            if len(selected) >= limit:
                break
            selected.append(row)
        if newest_with_result is not None and newest_with_result not in selected:
            # Drop the oldest meta turn so the data result stays visible.
            selected = selected[:-1] + [newest_with_result]
            selected.sort(key=lambda r: r.id, reverse=True)
        return [self._turn_context_dict(row, ref=f"T-{i + 1}") for i, row in enumerate(selected)]

    def latest_turn_with_result(self, *, session_id: str, user_id: str) -> dict[str, Any] | None:
        """Newest non-meta turn that still has a stored result (follow-up target fallback)."""
        meta = ("explain_previous", "result_followup", "help", "describe_object", "refine_previous",
                "draft_email", "full_results")
        with self.sessions.begin() as db:
            self._session(db, session_id, user_id, None)
            rows = list(db.scalars(
                select(ChatSessionLog).where(
                    ChatSessionLog.session_id == session_id,
                    ChatSessionLog.result_ref.is_not(None),
                ).order_by(ChatSessionLog.id.desc()).limit(20)
            ).all())
        for row in rows:
            if row.intent in meta:
                continue
            return self._turn_context_dict(row, ref="T-result")
        return self._turn_context_dict(rows[0], ref="T-result") if rows else None

    def get_turn(self, *, session_id: str, user_id: str, request_id: str) -> dict[str, Any] | None:
        with self.sessions.begin() as db:
            self._session(db, session_id, user_id, None)
            row = db.scalars(select(ChatSessionLog).where(
                ChatSessionLog.session_id == session_id, ChatSessionLog.request_id == request_id)).first()
            if row is None:
                return None
            return {
                "request_id": row.request_id,
                "question": row.user_prompt,
                "answer": row.answer_text,
                "intent": row.intent,
                "status": row.grounding_status,
                "objects": list(row.objects_used or []),
                "metrics": list(row.metrics_used or []),
                "sql": row.generated_sql,
                "result_ref": row.result_ref,
                "row_count": row.row_count,
                "as_of": row.as_of_date.isoformat() if row.as_of_date else None,
                "validation_issues": list(row.validation_issues or []),
                "attempt_count": row.attempt_count or 0,
            }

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

    