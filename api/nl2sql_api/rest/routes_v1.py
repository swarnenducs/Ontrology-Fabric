"""``/v1``: the user endpoints (plan.md §11a). Every ``{session_id}`` / ``{file_id}`` belongs to the caller or
the answer is 404 (never 403), so ids cannot be probed (SEC-01)."""
from __future__ import annotations

import json
import logging
import queue
import re
import threading
from typing import Any, Callable, Iterator

from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel

from nl2sql_api.graph.workflow import TurnOutcome
from nl2sql_api.rest.auth import Principal, rate_limited
from nl2sql_api.rest.deps import current_user, services
from nl2sql_api.rest.errors import ApiError
from nl2sql_api.graph.request_log import request_log_document
from nl2sql_api.rest.schemas import (
    AnswerEvent,
    AnswerPayload,
    CallLogEntry,
    ClarificationEvent,
    ContextOut,
    DoneEvent,
    ErrorEvent,
    ExportIn,
    ExportOut,
    FeedbackIn,
    FeedbackOut,
    FileOut,
    MeOut,
    MessageIn,
    MessagesOut,
    NotDocumentedEvent,
    ProgressEvent,
    RequestApiLogEntry,
    ResultOut,
    ResumeIn,
    SessionCreateIn,
    SessionDetail,
    SessionOut,
    StopOut,
    SessionPage,
    SummaryOut,
    TurnOut,
)
from nl2sql_api.services.chat_service import NothingToResume
from nl2sql_api.services.container import Services
from nl2sql_api.services.history_service import SessionNotFound, SessionView

log = logging.getLogger("nl2sql_api.rest")

router = APIRouter(prefix="/v1", tags=["v1"], dependencies=[Depends(current_user)])

_FILE_ID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
CONTENT_TYPES = {"pdf": "application/pdf",
                 "pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation"}
STEP_LABELS = {
    "manage_context": "Reading the conversation", "build_turn_context": "Loading earlier turns",
    "intent_router": "Understanding the request",
    "ground_question": "Finding the documented data", "clarify": "Waiting for your answer",
    "plan_strategy": "Planning the query", "generate_sql": "Writing the query", "validate_sql": "Checking the query",
    "correct_sql": "Correcting the query", "execute_sql": "Running the query",
    "review_result": "Checking the result answers the question",
    "analyst_agent": "Analysing the data (writing, running and checking queries)", "format_answer": "Writing the answer",
    "collect_params": "Collecting parameters", "execute_procedure": "Running the documented procedure",
    "describe_object": "Looking up the definition", "respond_not_documented": "Checking the documentation",
    "respond_failure": "Preparing the reply", "plan_document": "Planning the report",
    "call_ppt_mcp": "Building the PowerPoint", "call_pdf_mcp": "Building the PDF",
    "summarize_session": "Summarising the session", "save_summary": "Saving the summary", "log_turn": "Saving",
    "resolve_target_turn": "Finding the earlier answer", "explain_turn": "Explaining the earlier answer",
    "result_followup": "Using the earlier result", "rewrite_standalone": "Rewriting as a new question",
    "help_answer": "Listing what I can do", "draft_email": "Drafting the email",
    "full_results": "Preparing the Excel file",
}
SSE_RESPONSES: dict[int | str, dict[str, Any]] = {200: {
    "description": "Server-Sent Events: progress*, then answer | clarification | not_documented | error, then done",
    "content": {"text/event-stream": {"schema": {"type": "string"}}}}}


def _session(v: SessionView) -> SessionOut:
    return SessionOut(session_id=v.session_id, title=v.title, created_at=v.created_at,
                      last_activity_at=v.last_activity_at, turns=v.turns, summary_label=v.summary_label,
                      summary_text=v.summary_text)


def file_out(f: dict[str, Any]) -> FileOut:
    return FileOut(file_id=f["file_id"], format=f["format"], request_ids=list(f.get("request_ids") or []),
                   file_name=f.get("file_name"), size_bytes=f.get("size_bytes"), pages=f.get("pages"),
                   created_at=f.get("created_at"), download_url=f"/v1/exports/{f['file_id']}")


# ------------------------------------------------------------------------------------ SSE
def sse(event: str, data: BaseModel) -> str:
    return (f"event: {event}\n"
            f"data: {json.dumps(data.model_dump(mode='json', exclude_none=True), ensure_ascii=False)}\n\n")


def _payload(o: TurnOutcome) -> AnswerPayload | None:
    if not o.payload:
        return None
    data = dict(o.payload)
    if o.files and not data.get("files"):
        data["files"] = [file_out(f).model_dump(mode="json") for f in o.files]
    return AnswerPayload.model_validate(data)


def _calls(o: TurnOutcome) -> list[CallLogEntry]:
    out: list[CallLogEntry] = []
    for c in o.calls or []:
        try:
            out.append(CallLogEntry.model_validate(c))
        except Exception:  # noqa: BLE001 - skip a malformed entry rather than fail the whole SSE stream
            continue
    return out


def _log_fields(o: TurnOutcome) -> tuple[list[RequestApiLogEntry], dict[str, Any]]:
    doc = request_log_document(
        o.request_id, o.calls or [],
        question=None, answer=o.answer, status=o.status)
    api = [RequestApiLogEntry.model_validate(e) for e in doc.get("api") or []]
    return api, doc


def outcome_events(o: TurnOutcome) -> Iterator[str]:
    if o.status == "cancelled":  # stopped by the user: nothing to show, the question was discarded
        yield sse("done", DoneEvent(request_id=o.request_id, status=o.status, context_tokens=o.context_tokens))
        return
    payload = _payload(o)
    calls = _calls(o)
    api, log_doc = _log_fields(o)
    if o.status == "needs_input":
        yield sse("clarification", ClarificationEvent(request_id=o.request_id, question=o.question or {},
                                                      payload=payload, calls=calls, api=api, log=log_doc))
    elif o.status == "not_documented":
        yield sse("not_documented", NotDocumentedEvent(request_id=o.request_id, message=o.answer, payload=payload,
                                                       calls=calls, api=api, log=log_doc))
    elif o.status in ("answered", "exported", "summarized"):
        files = [file_out(f) for f in o.files]
        yield sse("answer", AnswerEvent(
            request_id=o.request_id, status=o.status, answer=o.answer, trace=o.trace, files=files,
            payload=payload,
            **{k: v for k, v in (o.payload or {}).items() if k.startswith("confidence_")},
            payload_version=(payload.payload_version if payload else None),
            blocks=(payload.blocks if payload else None),
            as_of=(payload.as_of if payload else (o.trace or {}).get("as_of") if o.trace else None),
            calls=calls, api=api, log=log_doc))
    else:  # failed | unavailable: the workflow's message is written for the user
        yield sse("error", ErrorEvent(code=o.status, message=o.answer or "The question could not be answered.",
                                      request_id=o.request_id, payload=payload, calls=calls, api=api, log=log_doc))
    yield sse("done", DoneEvent(request_id=o.request_id, status=o.status, context_tokens=o.context_tokens))


def stream_turn(run: Callable[[Callable[[str], None], Callable[[], bool]], TurnOutcome],
                release: Callable[[], None], request_id: str | None, chat: Any = None,
                session_id: str | None = None) -> StreamingResponse:
    """Run the turn in a worker thread and stream its progress.

    The turn is registered with the chat service, so ``POST /sessions/{id}/stop`` can end it at the next
    step; a client that disconnects mid-stream stops it the same way. The worker releases the session lease
    when the turn ends, before the stop call returns, so the next question is accepted at once.
    """
    events: queue.Queue[tuple[str, Any] | None] = queue.Queue()
    turn = chat.begin_turn(session_id) if chat is not None and session_id else None
    should_stop = turn.stop.is_set if turn is not None else (lambda: False)

    def worker() -> None:
        try:
            events.put(("outcome", run(lambda node: events.put(("progress", node)), should_stop)))
        except Exception:  # noqa: BLE001 - logged here; the client gets a generic error event
            log.exception("turn failed")
            events.put(("crash", None))
        finally:
            release()
            if turn is not None:
                chat.end_turn(session_id, turn)
            events.put(None)

    threading.Thread(target=worker, name="turn", daemon=True).start()

    def body() -> Iterator[str]:
        finished = False
        try:
            while (item := events.get()) is not None:
                kind, value = item
                if kind == "progress":
                    yield sse("progress", ProgressEvent(step=value,
                                                        label=STEP_LABELS.get(value, value.replace("_", " "))))
                elif kind == "outcome":
                    yield from outcome_events(value)
                else:
                    yield sse("error", ErrorEvent(code="internal_error", message="Something went wrong on our side.",
                                                  request_id=request_id))
                    yield sse("done", DoneEvent(request_id=request_id, status="failed"))
            finished = True
        finally:
            if not finished and turn is not None:  # the client went away: stop the turn too
                turn.stop.set()

    return StreamingResponse(body(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


# ------------------------------------------------------------------------------------ routes
@router.get("/me", response_model=MeOut)
def me(request: Request, user: Principal = Depends(current_user)) -> MeOut:
    s = request.app.state.settings
    return MeOut(user_id=user.user_id, roles=sorted(user.roles), environment=s.environment,
                 features={"ontology_upload": bool(s.MCP_UPLOAD_SECRET and (s.single_user or s.admin_keys)),
                           "procedures_available": s.is_azure, "exports": ["pptx", "pdf"],
                           "data_mode": "local_mirror" if s.is_local else "fabric"})


@router.post("/sessions", response_model=SessionOut, status_code=201)
def create_session(body: SessionCreateIn | None = None, user: Principal = Depends(current_user),
                   svc: Services = Depends(services)) -> SessionOut:
    return _session(svc.history.create_session(user.user_id, body.title if body else None))


@router.get("/sessions", response_model=SessionPage)
def list_sessions(q: str | None = Query(None, max_length=200), page: int = Query(1, ge=1, le=10_000),
                  page_size: int = Query(20, ge=1, le=100), user: Principal = Depends(current_user),
                  svc: Services = Depends(services)) -> SessionPage:
    rows = svc.history.list_sessions(user.user_id, (q or "").strip() or None, limit=page_size + 1,
                                     offset=(page - 1) * page_size)
    return SessionPage(items=[_session(v) for v in rows[:page_size]], page=page, page_size=page_size,
                       has_more=len(rows) > page_size)


@router.get("/sessions/{session_id}", response_model=SessionDetail)
def get_session(session_id: str, user: Principal = Depends(current_user),
                svc: Services = Depends(services)) -> SessionDetail:
    d = svc.history.detail(user.user_id, session_id)
    return SessionDetail(**_session(d["view"]).model_dump(), objects_used=d["objects_used"],
                         files=[file_out(f) for f in d["files"]], summary_status=d["summary_status"],
                         summary_covered_through=d["summary_covered_through"], last_snapshot_at=d["last_snapshot_at"])


@router.delete("/sessions/{session_id}", status_code=204)
def delete_session(session_id: str, user: Principal = Depends(current_user),
                   svc: Services = Depends(services)) -> Response:
    svc.history.delete_session(user.user_id, session_id)
    return Response(status_code=204)


@router.get("/sessions/{session_id}/messages", response_model=MessagesOut)
def get_messages(session_id: str, user: Principal = Depends(current_user),
                 svc: Services = Depends(services)) -> MessagesOut:
    return MessagesOut.model_validate(svc.chat.messages(user.user_id, session_id))


@router.post("/sessions/{session_id}/messages", responses=SSE_RESPONSES, response_class=StreamingResponse)
def send_message(session_id: str, body: MessageIn, request: Request, user: Principal = Depends(current_user),
                 svc: Services = Depends(services)) -> StreamingResponse:
    svc.history.check(user.user_id, session_id)  # 404 before the limit: foreign ids reveal nothing
    retry = request.app.state.message_limiter.hit(user.user_id)
    if retry is not None:
        raise rate_limited(retry)
    token = svc.chat.acquire(user.user_id, session_id)  # 409 when another turn is running
    return stream_turn(
        lambda on_step, should_stop: svc.workflow.run_turn(
            session_id, user.user_id, body.text, request_id=body.request_id, on_step=on_step,
            should_stop=should_stop),
        lambda: svc.chat.release(session_id, token), body.request_id, svc.chat, session_id)


@router.post("/sessions/{session_id}/resume", responses=SSE_RESPONSES, response_class=StreamingResponse)
def resume(session_id: str, body: ResumeIn, user: Principal = Depends(current_user),
           svc: Services = Depends(services)) -> StreamingResponse:
    token = svc.chat.acquire(user.user_id, session_id)
    try:
        pending = svc.workflow.pending(session_id, user.user_id)
        if pending is None:
            raise NothingToResume(session_id)
    except BaseException:
        svc.chat.release(session_id, token)
        raise
    return stream_turn(
        lambda on_step, should_stop: svc.workflow.resume(session_id, user.user_id, body.answer, on_step=on_step,
                                                         should_stop=should_stop),
        lambda: svc.chat.release(session_id, token), pending.get("request_id"), svc.chat, session_id)


@router.post("/sessions/{session_id}/stop", response_model=StopOut)
def stop_turn(session_id: str, user: Principal = Depends(current_user), svc: Services = Depends(services)) -> StopOut:
    """Stop the session's running answer. Returns once it has stopped and the session accepts a new message;
    the stopped question is discarded. ``stopped`` is false when nothing was running."""
    return StopOut(stopped=svc.chat.stop(user.user_id, session_id))


@router.get("/sessions/{session_id}/turns/{request_id}", response_model=TurnOut)
def get_turn(session_id: str, request_id: str, user: Principal = Depends(current_user),
             svc: Services = Depends(services)) -> TurnOut:
    """Underlying LLM/MCP call log for one turn (also stored on ``chat_session_log``)."""
    return TurnOut.model_validate(svc.history.turn(user.user_id, session_id, request_id))


@router.get("/sessions/{session_id}/results/{request_id}", response_model=ResultOut)
def get_result(session_id: str, request_id: str,
               limit: int | None = Query(None, ge=1, le=1000),
               page: int = Query(1, ge=1, le=10_000),
               page_size: int = Query(500, ge=1, le=1000),
               set_index: int | None = Query(None, ge=0, le=50, alias="set"),
               user: Principal = Depends(current_user), svc: Services = Depends(services)) -> ResultOut:
    """The rows behind one answer (the UI's Results tab). ``limit`` is legacy (= first page size)."""
    size = limit if limit is not None else page_size
    return ResultOut.model_validate(
        svc.history.result(user.user_id, session_id, request_id, page=page, page_size=size, set_index=set_index))


@router.get("/sessions/{session_id}/results/{request_id}/download")
def download_result(session_id: str, request_id: str,
                    format: str = Query("csv", pattern="^(csv|xlsx)$"),
                    set_index: int | None = Query(None, ge=0, le=50, alias="set"),
                    user: Principal = Depends(current_user), svc: Services = Depends(services)) -> Response:
    """CSV/XLSX of the stored (capped) result for one answered turn."""
    content, filename, media = svc.history.result_download(
        user.user_id, session_id, request_id, fmt=format, set_index=set_index)
    return Response(
        content,
        media_type=media,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/sessions/{session_id}/context", response_model=ContextOut)
def get_context(session_id: str, user: Principal = Depends(current_user),
                svc: Services = Depends(services)) -> ContextOut:
    return ContextOut.model_validate(svc.chat.context_info(user.user_id, session_id))


@router.post("/sessions/{session_id}/end", response_model=SummaryOut)
def end_session(session_id: str, user: Principal = Depends(current_user),
                svc: Services = Depends(services)) -> SummaryOut:
    r = svc.chat.end(user.user_id, session_id)
    if r is None:
        return SummaryOut(session_id=session_id, status="empty")
    return SummaryOut(session_id=r.session_id, status=r.status, summary_text=r.summary_text,
                      covered_through_request_id=r.covered_through_request_id, trigger=r.trigger, attempts=r.attempts)


@router.post("/sessions/{session_id}/exports", response_model=ExportOut, status_code=201)
def create_export(session_id: str, body: ExportIn, user: Principal = Depends(current_user),
                  svc: Services = Depends(services)) -> ExportOut:
    o = svc.chat.export(user.user_id, session_id, body.format, body.request_ids)
    if o.status != "exported" or not o.files:
        raise ApiError(409, "export_not_possible", o.answer or "There is nothing to export yet.")
    return ExportOut(request_id=o.request_id, message=o.answer, files=[file_out(f) for f in o.files])


@router.get("/exports/{file_id}", response_class=FileResponse,
            responses={200: {"content": {t: {} for t in CONTENT_TYPES.values()}}})
def download_export(file_id: str, user: Principal = Depends(current_user),
                    svc: Services = Depends(services)) -> FileResponse:
    if not _FILE_ID.match(file_id):  # SEC-08: traversal attempts are just unknown ids
        raise SessionNotFound(file_id)
    path, row = svc.history.export_file(user.user_id, file_id)
    return FileResponse(path, media_type=CONTENT_TYPES[row.format], filename=f"report-{file_id[:8]}.{row.format}")


@router.post("/sessions/{session_id}/feedback", response_model=FeedbackOut, status_code=201)
def feedback(session_id: str, body: FeedbackIn, user: Principal = Depends(current_user),
             svc: Services = Depends(services)) -> FeedbackOut:
    row = svc.history.add_feedback(user.user_id, session_id, body.request_id, body.rating, body.comment)
    return FeedbackOut(request_id=row.request_id, rating=row.rating, comment=row.comment)
