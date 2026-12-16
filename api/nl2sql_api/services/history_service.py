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
from nl2sql_api.paths import path_segment
from nl2sql_api.db.session_models import (
    TITLE,
    AnswerFeedback,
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

    def list_sessions(self, user_id: str, query: str | None = None, limit: int = 50,
                      offset: int = 0) -> list[SessionView]:
        """The user's sessions, most recent activity first; ``query`` searches titles and summaries."""
        with self.sessions() as db:
            stmt = select(ChatSession).where(ChatSession.user_id == user_id, ChatSession.deleted_at.is_(None))
            if query:
                like = f"%{query.strip()}%"
                stmt = stmt.outerjoin(SessionSummary, SessionSummary.session_id == ChatSession.session_id).where(
                    or_(ChatSession.title.ilike(like), SessionSummary.summary_text.ilike(like)))
            rows = db.scalars(stmt.order_by(ChatSession.last_activity_at.desc(), ChatSession.session_id)
                              .offset(offset).limit(limit)).all()
            return [self._view(db, r) for r in rows]

    def turns(self, user_id: str, session_id: str) -> list[TurnView]:
        """Every logged turn of the session, oldest first (the log is never compacted)."""
        with self.sessions() as db:
            self.owned(db, user_id, session_id)
            rows = db.scalars(select(ChatSessionLog).where(ChatSessionLog.session_id == session_id)
                              .order_by(ChatSessionLog.id)).all()
            return [TurnView(r.request_id, r.user_prompt, r.answer_text, r.intent, r.grounding_status, r.row_count,
                             r.created_at) for r in rows]

    def turn(self, user_id: str, session_id: str, request_id: str) -> dict[str, Any]:
        """One turn's audit fields + underlying call log (``GET /turns/{request_id}``)."""
        from nl2sql_api.graph.request_log import request_log_document

        with self.sessions() as db:
            self.owned(db, user_id, session_id)
            row = db.scalars(select(ChatSessionLog).where(ChatSessionLog.session_id == session_id,
                                                          ChatSessionLog.request_id == request_id)).first()
            if row is None:
                raise SessionNotFound(request_id)
            calls = list(row.call_log or [])
            status = row.grounding_status
            # Failure turns store the user-visible reason in answer_text; surface it in the JSON log.
            if not status and row.answer_text and row.answer_text.startswith(
                    ("The language model", "I could not", "chart ", "The query", "There are no")):
                status = "failed"
            log_doc = request_log_document(
                row.request_id, calls, latency_ms=row.latency_ms,
                question=row.user_prompt, answer=row.answer_text, status=status, intent=row.intent)
            return {
                "request_id": row.request_id,
                "question": row.user_prompt,
                "answer": row.answer_text,
                "intent": row.intent,
                "status": status,
                "latency_ms": row.latency_ms,
                "calls": calls,
                "api": log_doc.get("api") or [],
                "log": log_doc,
            }

    def detail(self, user_id: str, session_id: str) -> dict[str, Any]:
        """``GET /v1/sessions/{id}``: the view plus the summary's state, the objects used and the files."""
        with self.sessions() as db:
            row = self.owned(db, user_id, session_id)
            view = self._view(db, row)
            summary = db.scalars(select(SessionSummary).where(SessionSummary.session_id == session_id)).first()
            snapshot_at = db.scalar(select(func.max(ContextSnapshot.created_at))
                                    .where(ContextSnapshot.session_id == session_id))
            objects: set[str] = set()
            for used in db.scalars(select(ChatSessionLog.objects_used).where(ChatSessionLog.session_id == session_id)):
                objects.update(str(o) for o in used or [])
            files = [{"file_id": f.file_id, "format": f.format, "request_ids": list(f.request_ids or []),
                      "created_at": f.created_at}
                     for f in db.scalars(select(ExportFile).where(ExportFile.session_id == session_id)
                                         .order_by(ExportFile.created_at))]
        return {"view": view, "objects_used": sorted(objects), "files": files, "last_snapshot_at": snapshot_at,
                "summary_status": summary.status if summary else None,
                "summary_covered_through": summary.covered_through_request_id if summary else None}

    def add_feedback(self, user_id: str, session_id: str, request_id: str, rating: int,
                     comment: str | None = None) -> AnswerFeedback:
        """A thumbs up / down on one answer of the session; rating again replaces the earlier one. An unknown
        ``request_id`` (or one of another session) is ``SessionNotFound`` (API-07)."""
        with self.sessions.begin() as db:
            self.owned(db, user_id, session_id)
            turn = db.scalar(select(ChatSessionLog.id).where(ChatSessionLog.session_id == session_id,
                                                             ChatSessionLog.request_id == request_id))
            if turn is None:
                raise SessionNotFound(request_id)
            row = db.scalars(select(AnswerFeedback).where(AnswerFeedback.user_id == user_id,
                                                         AnswerFeedback.request_id == request_id)).first()
            if row is None:
                row = AnswerFeedback(user_id=user_id, session_id=session_id, request_id=request_id, rating=rating)
                db.add(row)
            row.rating, row.comment, row.created_at = rating, comment or None, utcnow()
            db.flush()
            db.expunge(row)
            return row

    def _load_result(self, user_id: str, session_id: str, request_id: str,
                     set_index: int | None = None) -> tuple[dict[str, Any], str | None, Any]:
        from nl2sql_api.graph.results import ResultStore, ResultStoreError

        with self.sessions() as db:
            self.owned(db, user_id, session_id)
            turn = db.scalars(select(ChatSessionLog).where(ChatSessionLog.session_id == session_id,
                                                          ChatSessionLog.request_id == request_id)).first()
            ref = turn.result_ref if turn is not None else None
            sql, as_of = (turn.generated_sql, turn.as_of_date) if turn is not None else (None, None)
        if not ref:
            raise SessionNotFound(request_id)
        try:
            stored = ResultStore(self.s.resolve(self.s.RESULTS_DIR)).load(ref)
        except ResultStoreError as exc:
            raise SessionNotFound(request_id) from exc
        sets = stored.get("result_sets") or []
        if set_index is not None and sets:
            if set_index >= len(sets):
                raise SessionNotFound(request_id)
            chosen = sets[set_index]
            stored = {**stored, "columns": chosen.get("columns") or [], "rows": chosen.get("rows") or [],
                      "row_count": chosen.get("row_count"), "truncated": bool(chosen.get("truncated"))}
        return stored, sql, as_of

    def result(self, user_id: str, session_id: str, request_id: str, limit: int | None = None,
               *, page: int = 1, page_size: int = 500, set_index: int | None = None) -> dict[str, Any]:
        """``GET /results/{request_id}``: paged rows for the UI's Results tab."""
        from nl2sql_api.graph.answer_payload import column_meta

        stored, sql, as_of = self._load_result(user_id, session_id, request_id, set_index=set_index)
        rows = list(stored.get("rows") or [])
        columns = list(stored.get("columns") or [])
        size = limit if limit is not None else page_size
        size = max(1, min(1000, int(size)))
        page = max(1, int(page))
        start = (page - 1) * size
        slice_rows = rows[start:start + size]
        total = int(stored.get("row_count") or len(rows))
        sample = rows[0] if rows else []
        metas = [column_meta(columns[i], sample[i] if i < len(sample) else None) for i in range(len(columns))]
        base = f"/v1/sessions/{session_id}/results/{request_id}"
        set_q = f"&set={set_index}" if set_index is not None else ""
        next_url = None
        if start + size < len(rows):
            next_url = f"{base}?page={page + 1}&page_size={size}{set_q}"
        return {
            "request_id": request_id, "columns": columns, "column_meta": metas, "rows": slice_rows,
            "row_count": total, "truncated": bool(stored.get("truncated")), "shown": len(slice_rows),
            "page": page, "page_size": size, "next_page_url": next_url,
            "download_urls": {
                "csv": f"{base}/download?format=csv{set_q}",
                "xlsx": f"{base}/download?format=xlsx{set_q}",
            },
            "sql": stored.get("sql") or sql,
            "as_of": stored.get("as_of") or (as_of.isoformat() if as_of else None),
            "data_through": stored.get("data_through"), "data_mode": stored.get("data_mode"),
        }

    def result_download(self, user_id: str, session_id: str, request_id: str, *, fmt: str = "csv",
                        set_index: int | None = None) -> tuple[bytes, str, str]:
        from nl2sql_api.graph.answer_payload import result_to_csv, result_to_xlsx

        stored, _, _ = self._load_result(user_id, session_id, request_id, set_index=set_index)
        columns = list(stored.get("columns") or [])
        rows = list(stored.get("rows") or [])
        if fmt == "xlsx":
            return (result_to_xlsx(columns, rows), f"{request_id}.xlsx",
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
        return result_to_csv(columns, rows), f"{request_id}.csv", "text/csv; charset=utf-8"

    def export_file(self, user_id: str, file_id: str) -> tuple[Path, ExportFile]:
        """The file behind ``/v1/exports/{file_id}``: owner-checked, never a client-supplied path (SEC-08)."""
        with self.sessions() as db:
            row = db.get(ExportFile, file_id)
            if row is None or row.user_id != user_id:
                raise SessionNotFound(file_id)
            self.owned(db, user_id, row.session_id)
            db.expunge(row)
        # only from EXPORTS_DIR/<user>/<session>/ (SEC-08), whatever rel_path says
        folder = (self.s.resolve(self.s.EXPORTS_DIR) / path_segment(user_id) / path_segment(row.session_id)).resolve()
        path = (self.s.resolve(self.s.EXPORTS_DIR) / row.rel_path).resolve()
        if path.parent != folder or not path.is_file():
            raise SessionNotFound(file_id)
        return path, row
