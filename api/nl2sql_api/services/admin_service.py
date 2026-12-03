"""What the ``/admin`` routes do (plan.md §11a): backlog triage, feedback and session metadata for support,
retention, and the health / readiness checks. Session metadata never includes result rows.
"""
from __future__ import annotations

import shutil
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Literal

from langgraph.checkpoint.base import BaseCheckpointSaver
from sqlalchemy import delete, func, or_, select, text
from sqlalchemy.orm import Session, sessionmaker

from nl2sql_api.config import Settings
from nl2sql_api.db.migrate import check_schema_current
from nl2sql_api.db.session_models import (
    AnswerFeedback,
    ChatSession,
    ChatSessionLog,
    ContextSnapshot,
    OntologyBacklog,
    SessionSummary,
    utcnow,
)
from nl2sql_api.graph.mcp_gateway import McpGateway
from nl2sql_api.paths import path_segment

BacklogStatus = Literal["open", "accepted", "rejected", "done"]


class NotFound(LookupError):
    """An admin route's id does not exist (404)."""


@dataclass(frozen=True)
class PurgeReport:
    sessions: int
    checkpoint_threads: int
    snapshots: int
    result_dirs: int


class AdminService:
    def __init__(self, settings: Settings, sessions: sessionmaker[Session], mcp: McpGateway,
                 checkpointer: BaseCheckpointSaver, results_root: Path) -> None:
        self.s = settings
        self.sessions = sessions
        self.mcp = mcp
        self.checkpointer = checkpointer
        self.results_root = results_root

    # ------------------------------------------------------------------ backlog
    def backlog(self, status: str | None = None, limit: int = 200) -> list[OntologyBacklog]:
        with self.sessions() as db:
            stmt = select(OntologyBacklog)
            if status:
                stmt = stmt.where(OntologyBacklog.status == status)
            return list(db.scalars(stmt.order_by(OntologyBacklog.id.desc()).limit(limit)))

    def triage(self, item_id: int, status: BacklogStatus, note: str | None, actor: str) -> OntologyBacklog:
        with self.sessions.begin() as db:
            row = db.get(OntologyBacklog, item_id)
            if row is None:
                raise NotFound(str(item_id))
            row.status, row.triaged_by, row.updated_at = status, actor, utcnow()
            if note is not None:
                row.triage_note = note or None
            db.flush()
            db.expunge(row)
            return row

    # ------------------------------------------------------------------ feedback & sessions
    def feedback(self, rating: int | None = None, limit: int = 200) -> list[AnswerFeedback]:
        with self.sessions() as db:
            stmt = select(AnswerFeedback)
            if rating is not None:
                stmt = stmt.where(AnswerFeedback.rating == rating)
            return list(db.scalars(stmt.order_by(AnswerFeedback.id.desc()).limit(limit)))

    def session_metadata(self, user_id: str | None = None, limit: int = 200) -> list[dict[str, Any]]:
        """Support / audit view: ids, dates, turn counts and the summary. No questions' results."""
        with self.sessions() as db:
            turns = (select(ChatSessionLog.session_id, func.count().label("n"))
                     .group_by(ChatSessionLog.session_id).subquery())
            stmt = (select(ChatSession, SessionSummary, turns.c.n)
                    .outerjoin(SessionSummary, SessionSummary.session_id == ChatSession.session_id)
                    .outerjoin(turns, turns.c.session_id == ChatSession.session_id))
            if user_id:
                stmt = stmt.where(ChatSession.user_id == user_id)
            out = []
            for s, summary, n in db.execute(stmt.order_by(ChatSession.last_activity_at.desc()).limit(limit)):
                out.append({"session_id": s.session_id, "user_id": s.user_id, "title": s.title,
                            "created_at": s.created_at, "last_activity_at": s.last_activity_at,
                            "deleted_at": s.deleted_at, "turns": int(n or 0),
                            "summary_status": summary.status if summary else None,
                            "summary_text": summary.summary_text if summary else None})
            return out

    # ------------------------------------------------------------------ retention
    def purge(self, now: datetime | None = None) -> PurgeReport:
        """Deleted sessions, and sessions idle for ``RETENTION_DAYS``, lose their checkpoints, context
        snapshots and stored results. The turn log, summaries, feedback and audit rows stay."""
        now = now or utcnow()
        cutoff = now - timedelta(days=self.s.RETENTION_DAYS)
        with self.sessions() as db:
            ids = list(db.scalars(select(ChatSession.session_id).where(
                or_(ChatSession.deleted_at.is_not(None), ChatSession.last_activity_at < cutoff))))
        threads = snapshots = dirs = 0
        root = self.results_root.resolve()
        for sid in ids:
            if self.checkpointer.get_tuple({"configurable": {"thread_id": sid, "checkpoint_ns": ""}}) is not None:
                threads += 1
            self.checkpointer.delete_thread(sid)
            with self.sessions.begin() as db:
                snapshots += db.execute(delete(ContextSnapshot).where(ContextSnapshot.session_id == sid)).rowcount or 0
            folder = (root / path_segment(sid)).resolve()
            if folder.is_relative_to(root) and folder != root and folder.is_dir():
                shutil.rmtree(folder)
                dirs += 1
        return PurgeReport(len(ids), threads, snapshots, dirs)

    # ------------------------------------------------------------------ health
    def _context_db(self) -> dict[str, Any]:
        try:
            with self.sessions() as db:
                db.execute(text("SELECT 1"))
                check_schema_current(db.get_bind())
            return {"status": "ok"}
        except Exception as exc:  # noqa: BLE001 - reported to admins as a type only
            return {"status": "error", "error": type(exc).__name__}

    def _ontology(self) -> dict[str, Any]:
        try:
            st = self.mcp.ontology_status()
        except Exception as exc:  # noqa: BLE001
            return {"status": "error", "error": type(exc).__name__}
        return {"status": "ok" if st.status == "ok" else "degraded", **st.model_dump(exclude={"status"}),
                "integrity": st.status}

    def deep_health(self) -> dict[str, Any]:
        """``/admin/health/deep``: context DB, MCP server (ontology, index, Gold data mode) and the LLM
        configuration. The chat model is not called (that costs a request); its settings are checked."""
        db, onto = self._context_db(), self._ontology()
        llm = {"status": "ok" if (self.s.LLM_CHAT_MODEL or self.s.LLM_PROVIDER == "openai") else "error",
               "provider": self.s.LLM_PROVIDER, "model": self.s.LLM_CHAT_MODEL}
        parts = {"context_db": db, "mcp": onto, "llm": llm}
        status = "ok" if all(p["status"] == "ok" for p in parts.values()) else "degraded"
        return {"status": status, **parts}

    def ready(self) -> bool:
        """``/ready``: the context DB answers with the current schema and the MCP server reports its index."""
        return self._context_db()["status"] == "ok" and self._ontology()["status"] != "error"
