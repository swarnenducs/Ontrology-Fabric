"""Session summaries and their triggers (plan.md §9.4).

``SummaryService.summarize(session_id, trigger)`` writes the one final ``SessionSummary`` of a session:

* **Idempotent** (SUM-20): keyed by ``(session_id, covered_through_request_id)``. A summary that already covers
  the latest logged turn is returned as is; concurrent callers wait on a lease (an atomic UPDATE on the summary
  row) instead of summarising twice.
* **Retried** (SUM-21): up to ``SUMMARY_MAX_ATTEMPTS`` with exponential backoff; then ``failed`` (listed as
  "summary pending") until the next trigger or an admin retry (SUM-22).
* **Checked** (SUM-31 – SUM-33): an answer naming a number, a table/view/procedure or result rows that the
  session never produced is rejected and counts as a failed attempt.
* **Complete across compactions** (SUM-07): the prompt gets the latest ``ContextSnapshot`` plus the turns logged
  after it; NOT_DOCUMENTED requests, objects and files are filled from the log, not only from the model.

``SummaryJobs`` runs the background triggers (new session, idle) on a thread pool. Jobs are rows with
``status='pending'``, so a restarted app picks them up again (SUM-23).
"""
from __future__ import annotations

import logging
import re
import threading
import time
import uuid
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Callable

from sqlalchemy import or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from nl2sql_api.config import Settings
from nl2sql_api.db.session_models import (
    ChatSession,
    ChatSessionLog,
    ContextSnapshot,
    ExportFile,
    SessionSummary,
    utcnow,
)
from nl2sql_api.graph.results import ResultStore, ResultStoreError
from nl2sql_api.llm_errors import is_rate_limited, retry_after_s
from nl2sql_api.prompts.models import SessionSummaryOutput
from nl2sql_api.prompts.runner import StructuredLLM

log = logging.getLogger(__name__)

SMALL_COUNTS = 10  # "three questions": integers up to this are counts, not facts from the data
MAX_VERBATIM_ROWS = 5  # SUM-33
_DATE = re.compile(r"\b\d{4}-\d{2}-\d{2}\b")
_NUMBER = re.compile(r"(?<![\w.])-?\d[\d,]*(?:\.\d+)?")
_OBJECT = re.compile(r"\b(?:dbo\.)?((?:fact|dim|vw|usp)_[A-Za-z0-9_]+)\b", re.IGNORECASE)


@dataclass(frozen=True)
class SummaryResult:
    session_id: str
    status: str  # done | failed | pending
    summary_text: str | None
    covered_through_request_id: str | None
    trigger: str | None
    attempts: int


@dataclass
class _Sources:
    """Everything the session produced; a summary may only use facts from here."""

    turns: list[dict[str, Any]]  # turns after the latest snapshot (prompt input)
    all_logs: list[ChatSessionLog]
    snapshot: ContextSnapshot | None
    files: list[str]
    latest: str | None

    @property
    def text(self) -> str:
        parts = [r.answer_text or "" for r in self.all_logs] + [r.user_prompt for r in self.all_logs]
        if self.snapshot is not None:
            parts.append(self.snapshot.summary_text)
        return "\n".join(parts)

    @property
    def objects(self) -> set[str]:
        return {o.split(".")[-1].lower() for r in self.all_logs for o in (r.objects_used or [])}


# ---------------------------------------------------------------------- accuracy checks (SUM-31 – SUM-33)


def _numbers(text: str) -> list[str]:
    dates = _DATE.findall(text)
    rest = _DATE.sub(" ", text)
    return dates + [n for n in _NUMBER.findall(rest)]


def _value(token: str) -> float | None:
    try:
        return float(token.replace(",", ""))
    except ValueError:
        return None


def invented_numbers(summary_text: str, source_text: str) -> list[str]:
    """Numbers in the summary that the session never produced. A decimal must match a source number to
    2 dp; an integer may also be a source number rounded (``1,234,568`` for ``1,234,567.89``); dates must
    match exactly; integers up to ``SMALL_COUNTS`` are counts ("3 questions"), not data."""
    exact: set[str] = set()
    rounded: set[int] = set()
    for token in _numbers(source_text):
        if _DATE.fullmatch(token):
            exact.add(token)
            continue
        v = _value(token)
        if v is not None:
            exact.add(f"{v:.2f}")
            rounded.add(round(v))
    out = []
    for token in _numbers(summary_text):
        if _DATE.fullmatch(token):
            if token not in exact:
                out.append(token)
            continue
        v = _value(token)
        if v is None:
            continue
        if v.is_integer() and "." not in token:
            if abs(v) <= SMALL_COUNTS or round(v) in rounded:
                continue
        elif f"{v:.2f}" in exact:
            continue
        out.append(token)
    return out


def invented_objects(summary_text: str, objects: set[str]) -> list[str]:
    return sorted({m.group(1) for m in _OBJECT.finditer(summary_text) if m.group(1).lower() not in objects})


def verbatim_rows(summary_text: str, rows: list[list[Any]]) -> int:
    """Longest run of consecutive result rows whose every value appears in the summary."""
    best = run = 0
    for row in rows:
        values = [str(v) for v in row if v not in (None, "")]
        if values and all(v in summary_text for v in values):
            run += 1
            best = max(best, run)
        else:
            run = 0
    return best


def summary_text_of(out: SessionSummaryOutput) -> str:
    return "\n".join([out.summary_text, *out.key_findings, *out.questions, *out.metrics, *out.queries_run])


# ---------------------------------------------------------------------- service


class SummaryRejected(ValueError):
    pass


class SummaryService:
    def __init__(self, settings: Settings, sessions: sessionmaker[Session], llm: StructuredLLM,
                 results: ResultStore, *, sleep: Callable[[float], None] = time.sleep) -> None:
        self.s = settings
        self.sessions = sessions
        self.llm = llm
        self.results = results
        self.sleep = sleep

    # ------------------------------------------------------------------ reads
    def _sources(self, db: Session, session_id: str) -> _Sources:
        logs = list(db.scalars(select(ChatSessionLog).where(ChatSessionLog.session_id == session_id)
                               .order_by(ChatSessionLog.id)))
        snap = db.scalars(select(ContextSnapshot).where(ContextSnapshot.session_id == session_id)
                          .order_by(ContextSnapshot.version.desc()).limit(1)).first()
        after = logs
        if snap is not None and snap.covered_through_request_id:
            ids = [r.request_id for r in logs]
            if snap.covered_through_request_id in ids:
                after = logs[ids.index(snap.covered_through_request_id) + 1:]
        files = [f"{f.format}: {f.rel_path.rsplit('/', 1)[-1]}" for f in db.scalars(
            select(ExportFile).where(ExportFile.session_id == session_id).order_by(ExportFile.created_at))]
        turns = [{"request_id": r.request_id, "question": r.user_prompt,
                  "status": r.grounding_status or r.intent or "", "objects_used": list(r.objects_used or []),
                  "metrics_used": list(r.metrics_used or []), "answer": r.answer_text or ""} for r in after]
        return _Sources(turns, logs, snap, files, logs[-1].request_id if logs else None)

    def latest_request_id(self, session_id: str) -> str | None:
        with self.sessions() as db:
            return db.scalar(select(ChatSessionLog.request_id).where(ChatSessionLog.session_id == session_id)
                             .order_by(ChatSessionLog.id.desc()).limit(1))

    def get(self, session_id: str) -> SummaryResult | None:
        with self.sessions() as db:
            row = db.scalars(select(SessionSummary).where(SessionSummary.session_id == session_id)).first()
            return _result(row) if row else None

    # ------------------------------------------------------------------ lease
    def _ensure_row(self, session_id: str, user_id: str) -> None:
        try:
            with self.sessions.begin() as db:
                if db.scalar(select(SessionSummary.id).where(SessionSummary.session_id == session_id)) is None:
                    db.add(SessionSummary(session_id=session_id, user_id=user_id, status="pending", attempts=0))
        except IntegrityError:  # another caller created it first
            pass

    def _claim(self, session_id: str) -> str | None:
        token, now = str(uuid.uuid4()), utcnow()
        with self.sessions.begin() as db:
            done = db.execute(update(SessionSummary).where(
                SessionSummary.session_id == session_id,
                or_(SessionSummary.lease_until.is_(None), SessionSummary.lease_until < now)).values(
                lease_token=token, lease_until=now + timedelta(seconds=self.s.SUMMARY_LEASE_S)))
        return token if done.rowcount == 1 else None

    def _release(self, session_id: str, token: str) -> None:
        with self.sessions.begin() as db:
            db.execute(update(SessionSummary).where(SessionSummary.session_id == session_id,
                                                    SessionSummary.lease_token == token)
                       .values(lease_token=None, lease_until=None))

    def _update(self, session_id: str, token: str, **values: Any) -> None:
        with self.sessions.begin() as db:
            db.execute(update(SessionSummary).where(SessionSummary.session_id == session_id,
                                                    SessionSummary.lease_token == token)
                       .values(updated_at=utcnow(), **values))

    def _defer(self, session_id: str, token: str, trigger: str, wait_s: float) -> None:
        """Keep the job pending but out of reach until ``now + wait_s``: the lease is dropped and
        ``lease_until`` becomes a not-before time, which the sweeper (``pending_jobs``) already honours."""
        with self.sessions.begin() as db:
            db.execute(update(SessionSummary).where(SessionSummary.session_id == session_id,
                                                    SessionSummary.lease_token == token)
                       .values(status="pending", trigger=trigger, lease_token=None,
                               lease_until=utcnow() + timedelta(seconds=wait_s), updated_at=utcnow()))

    def _cooling_down(self, session_id: str) -> bool:
        with self.sessions() as db:
            row = db.scalars(select(SessionSummary).where(SessionSummary.session_id == session_id)).first()
            return bool(row and row.status == "pending" and row.lease_token is None
                        and row.lease_until is not None and row.lease_until > utcnow())

    # ------------------------------------------------------------------ summarise
    def summarize(self, session_id: str, trigger: str, *, wait: bool = True) -> SummaryResult | None:
        """Write (or return the current) final summary. ``None``: nothing to summarise, or (``wait=False``)
        another worker holds the session."""
        with self.sessions() as db:
            session = db.get(ChatSession, session_id)
            if session is None or session.deleted_at is not None:
                return None
            user_id = session.user_id
            last_activity = session.last_activity_at
            sources = self._sources(db, session_id)
        if sources.latest is None and sources.snapshot is None:
            return None  # sessions with no turns get no summary (SUM-05)
        self._ensure_row(session_id, user_id)
        if self._cooling_down(session_id):  # a rate-limited job waits for the sweeper; do not block the caller
            return self.get(session_id)
        deadline = time.monotonic() + self.s.SUMMARY_LEASE_S
        while True:
            current = self.get(session_id)
            if current and current.status == "done" and current.covered_through_request_id == sources.latest:
                return current
            token = self._claim(session_id)
            if token is not None:
                break
            if not wait or time.monotonic() > deadline:
                return None
            time.sleep(0.05)
        try:
            with self.sessions() as db:  # re-read after taking the lease: new turns may have arrived
                sources = self._sources(db, session_id)
            current = self.get(session_id)
            if current and current.status == "done" and current.covered_through_request_id == sources.latest:
                return current
            self._update(session_id, token, status="pending", trigger=trigger, attempts=0)
            for attempt in range(1, self.s.SUMMARY_MAX_ATTEMPTS + 1):
                self._update(session_id, token, attempts=attempt)
                try:
                    values = self._summarise_once(sources)
                except Exception as exc:  # LLM failure or a rejected summary
                    name = type(exc).__name__
                    log.warning("summary of session %s, attempt %d failed: %s", session_id, attempt,
                                exc if isinstance(exc, SummaryRejected) else name)
                    # Provider rate limit: no quick retries (they fail too and eat the quota chat needs).
                    # Park the job; the sweeper tries again after the cool-down, until the session has been
                    # quiet too long, then it is failed (admin retry or a new chat can still bring it back).
                    if is_rate_limited(exc):
                        if utcnow() - last_activity > timedelta(hours=self.s.SUMMARY_RATE_LIMIT_GIVE_UP_H):
                            self._update(session_id, token, status="failed", trigger=trigger)
                        else:
                            wait_s = max(self.s.SUMMARY_RATE_LIMIT_COOLDOWN_MIN * 60.0, retry_after_s(exc) or 0.0)
                            self._defer(session_id, token, trigger, wait_s)
                        break
                    if attempt < self.s.SUMMARY_MAX_ATTEMPTS:
                        self.sleep(self.s.SUMMARY_RETRY_BASE_S * 2 ** (attempt - 1))
                    continue
                self._update(session_id, token, status="done", trigger=trigger,
                             covered_through_request_id=sources.latest, request_id=sources.latest, **values)
                break
            else:
                self._update(session_id, token, status="failed", trigger=trigger)
        finally:
            self._release(session_id, token)
        return self.get(session_id)

    def _summarise_once(self, src: _Sources) -> dict[str, Any]:
        out: SessionSummaryOutput = self.llm.invoke("SESSION_SUMMARY_PROMPT", {
            "earlier_summary": src.snapshot.summary_text if src.snapshot else "", "turns": src.turns,
            "files": src.files}, SessionSummaryOutput)
        text = summary_text_of(out)
        problems = []
        if numbers := invented_numbers(text, src.text):
            problems.append(f"numbers not in the session: {numbers[:5]}")
        if objects := invented_objects(text, src.objects):
            problems.append(f"objects not used in the session: {objects[:5]}")
        for r in src.all_logs:
            if r.result_ref:
                try:
                    rows = self.results.load(r.result_ref)["rows"]
                except ResultStoreError:
                    continue
                if verbatim_rows(text, rows) > MAX_VERBATIM_ROWS:
                    problems.append(f"copies rows of result {r.request_id}")
        if problems:
            raise SummaryRejected("; ".join(problems))
        logged_nd = [{"request": r.user_prompt, "reason": (r.answer_text or "").splitlines()[-1][:300]}
                     for r in src.all_logs if r.grounding_status == "not_documented"]
        seen = {d.request.casefold() for d in out.not_documented_requests}
        not_documented = [d.model_dump() for d in out.not_documented_requests] + [
            d for d in logged_nd if d["request"].casefold() not in seen]
        objects = sorted({o for r in src.all_logs for o in (r.objects_used or [])})
        return {"summary_text": out.summary_text, "key_metrics_json": out.key_findings, "objects_used": objects,
                "not_documented_requests": not_documented,
                "clarifications": [c.model_dump() for c in out.clarifications], "files_generated": src.files}

    # ------------------------------------------------------------------ triggers
    def _needs_summary(self, db: Session, session_ids: list[str], *, include_failed: bool = True) -> list[str]:
        """Sessions with turns that no done summary covers yet and no job already queued."""
        out = []
        for sid in session_ids:
            latest = db.scalar(select(ChatSessionLog.request_id).where(ChatSessionLog.session_id == sid)
                               .order_by(ChatSessionLog.id.desc()).limit(1))
            if latest is None:
                continue
            row = db.scalars(select(SessionSummary).where(SessionSummary.session_id == sid)).first()
            if row is None or (include_failed and row.status == "failed") or (
                    row.status == "done" and row.covered_through_request_id != latest):
                out.append(sid)  # pending rows are already queued: the sweeper runs them
        return out

    def mark_pending(self, session_id: str, trigger: str) -> None:
        with self.sessions() as db:
            user_id = db.scalar(select(ChatSession.user_id).where(ChatSession.session_id == session_id))
        if user_id is None:
            return
        self._ensure_row(session_id, user_id)
        with self.sessions.begin() as db:
            db.execute(update(SessionSummary).where(SessionSummary.session_id == session_id,
                                                    SessionSummary.lease_token.is_(None))
                       .values(status="pending", trigger=trigger, attempts=0, updated_at=utcnow()))

    def sessions_for_new_session(self, user_id: str, exclude_session_id: str) -> list[str]:
        with self.sessions() as db:
            ids = list(db.scalars(select(ChatSession.session_id).where(
                ChatSession.user_id == user_id, ChatSession.session_id != exclude_session_id,
                ChatSession.deleted_at.is_(None))))
            return self._needs_summary(db, ids)

    def idle_sessions(self, now: datetime | None = None) -> list[str]:
        if not self.s.idle_summary_enabled:
            return []
        cutoff = (now or utcnow()) - timedelta(minutes=self.s.SESSION_IDLE_SUMMARY_MIN)
        with self.sessions() as db:
            ids = list(db.scalars(select(ChatSession.session_id).where(
                ChatSession.deleted_at.is_(None), ChatSession.last_activity_at < cutoff)))
            # Skip failed rows on the idle sweep: rate-limited jobs stay pending with a cool-down instead
            # (see summarize), and other failures already had their quick retries. New-session / admin retry
            # still re-queue failed summaries.
            return self._needs_summary(db, ids, include_failed=False)

    def pending_jobs(self) -> list[tuple[str, str]]:
        """Queued or abandoned jobs: pending rows whose lease is free or expired (SUM-23)."""
        now = utcnow()
        with self.sessions() as db:
            rows = db.execute(select(SessionSummary.session_id, SessionSummary.trigger).join(
                ChatSession, ChatSession.session_id == SessionSummary.session_id).where(
                SessionSummary.status == "pending", ChatSession.deleted_at.is_(None),
                or_(SessionSummary.lease_until.is_(None), SessionSummary.lease_until < now)))
            return [(sid, trig or "new_session") for sid, trig in rows]

    def failed_sessions(self) -> list[str]:
        with self.sessions() as db:
            return list(db.scalars(select(SessionSummary.session_id).where(SessionSummary.status == "failed")))


def _result(row: SessionSummary) -> SummaryResult:
    return SummaryResult(row.session_id, row.status, row.summary_text, row.covered_through_request_id, row.trigger,
                         row.attempts)


# ---------------------------------------------------------------------- background jobs


@dataclass
class SummaryJobs:
    """Runs summary triggers off the request path. ``start()`` adds a sweeper thread that picks up pending
    jobs (also those left by a crashed process) and idle sessions every ``SUMMARY_SWEEP_INTERVAL_S``."""

    service: SummaryService
    workers: int = 2
    _pool: ThreadPoolExecutor = field(init=False)
    _futures: list[Future] = field(default_factory=list, init=False)
    _stop: threading.Event = field(default_factory=threading.Event, init=False)
    _sweeper: threading.Thread | None = field(default=None, init=False)
    _inflight: set[str] = field(default_factory=set, init=False)
    _lock: threading.Lock = field(default_factory=threading.Lock, init=False)

    def __post_init__(self) -> None:
        self._pool = ThreadPoolExecutor(max_workers=self.workers, thread_name_prefix="summary")

    def submit(self, session_id: str, trigger: str) -> Future | None:
        with self._lock:
            if session_id in self._inflight:
                return None
            self._inflight.add(session_id)
        self.service.mark_pending(session_id, trigger)
        fut = self._pool.submit(self._run, session_id, trigger)
        self._futures.append(fut)
        return fut

    def _run(self, session_id: str, trigger: str) -> SummaryResult | None:
        try:
            return self.service.summarize(session_id, trigger, wait=False)
        except Exception:  # never kill the worker; the row stays pending and the sweeper retries it
            log.exception("summary job for session %s failed", session_id)
            return None
        finally:
            with self._lock:
                self._inflight.discard(session_id)

    def on_new_session(self, user_id: str, new_session_id: str) -> list[str]:
        ids = self.service.sessions_for_new_session(user_id, new_session_id)
        for sid in ids:
            self.submit(sid, "new_session")
        return ids

    def sweep(self, now: datetime | None = None) -> list[str]:
        started = []
        for sid, trigger in self.service.pending_jobs():
            if self.submit(sid, trigger):
                started.append(sid)
        for sid in self.service.idle_sessions(now):
            if self.submit(sid, "idle"):
                started.append(sid)
        return started

    def retry_failed(self) -> list[str]:
        ids = self.service.failed_sessions()
        for sid in ids:
            self.submit(sid, self.service.get(sid).trigger or "end")
        return ids

    def wait(self, timeout: float = 60.0) -> None:
        for fut in list(self._futures):
            fut.result(timeout=timeout)

    def start(self) -> None:
        if self._sweeper is None:
            self._sweeper = threading.Thread(target=self._loop, name="summary-sweeper", daemon=True)
            self._sweeper.start()

    def _loop(self) -> None:
        while not self._stop.wait(self.service.s.SUMMARY_SWEEP_INTERVAL_S):
            try:
                self.sweep()
            except Exception:
                log.exception("summary sweep failed")

    def stop(self) -> None:
        self._stop.set()
        self._pool.shutdown(wait=True)
