"""``/admin``: admin key **and** Admin-role JWT on every route (plan.md §11a, KEY-01 – KEY-08)."""
from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path

from fastapi import APIRouter, Depends, Query, Request

from fastapi.responses import Response, StreamingResponse
from nl2sql_api.db.session_models import OntologyVersion
from nl2sql_api.services.ontology_versions import OntologyVersions
from nl2sql_api import __version__
from nl2sql_api.graph.mcp_gateway import McpError
from nl2sql_api.rest.auth import AdminCaller
from nl2sql_api.rest.deps import admin_caller, services
from nl2sql_api.rest.errors import ApiError
from nl2sql_api.rest.schemas import (
    AdminFeedbackOut,
    AdminSessionOut,
    BacklogOut,
    BacklogPatchIn,
    ConfigOut,
    EvalOut,
    OntologyOut,
    OntologyUploadIn,
    OntologyUploadOut,
    OntologyVersionOut,
    PurgeOut,
    ReindexOut,
    RetryOut,
)
from nl2sql_api.services.container import Services

log = logging.getLogger("nl2sql_api.rest")

router = APIRouter(prefix="/admin", tags=["admin"], dependencies=[Depends(admin_caller)])

PROMPT_VERSIONS = Path(__file__).resolve().parents[1] / "prompts" / "prompt_versions.json"
REINDEX_ACTION = ("The retrieval index belongs to the MCP server: run scripts/index_ontology_chroma.py there "
                  "and restart it (or deploy a new image).")


def _ontology(svc: Services) -> OntologyOut:
    try:
        return OntologyOut.model_validate(svc.workflow.deps.mcp.ontology_status().model_dump())
    except McpError as exc:
        raise ApiError(503, "mcp_unavailable", "The MCP server could not be reached.") from exc


@router.get("/health/deep")
def deep_health(svc: Services = Depends(services)) -> dict:
    return svc.admin.deep_health()


@router.get("/config", response_model=ConfigOut)
def config(request: Request, svc: Services = Depends(services)) -> ConfigOut:
    s = request.app.state.settings
    versions = {name: v["version"] for name, v in json.loads(PROMPT_VERSIONS.read_text("utf-8")).items()}
    try:
        onto = _ontology(svc)
    except ApiError:
        onto = None
    return ConfigOut(environment=s.environment, api_version=__version__, settings=s.public_view(),
                     prompt_versions=versions, ontology=onto)


@router.get("/ontology/integrity", response_model=OntologyOut)
def ontology_integrity(svc: Services = Depends(services)) -> OntologyOut:
    return _ontology(svc)


def _versions(request: Request, svc: Services = Depends(services)) -> OntologyVersions:
    secret = request.app.state.settings.MCP_UPLOAD_SECRET
    if not secret:
        raise ApiError(503, "upload_disabled", "Ontology uploads are disabled.")
    return OntologyVersions(svc.admin.sessions, svc.workflow.deps.mcp, secret.get_secret_value())


@router.get("/ontology/versions", response_model=list[OntologyVersionOut])
def ontology_versions(archive: OntologyVersions = Depends(_versions)):
    try:
        return archive.history()
    except McpError as exc:
        raise ApiError(503, "mcp_unavailable", "Cannot verify the active ontology.") from exc


@router.get("/ontology/versions/{number}", response_class=Response)
def ontology_source(number: int, svc: Services = Depends(services)):
    with svc.admin.sessions() as db:
        row = db.get(OntologyVersion, number)
        if not row:
            raise ApiError(404, "not_found", "Ontology revision not found.")
        ext = row.filename.rsplit(".", 1)[-1].lower()
        ext = ext if ext in ("yml", "yaml") else "md"
        return Response(row.markdown, media_type="text/markdown" if ext == "md" else "application/yaml", headers={
            "Content-Disposition": f'attachment; filename="ontology-{number}.{ext}"', "Cache-Control": "no-store"})


@router.post("/ontology/upload", response_model=OntologyUploadOut,
             responses={200: {"content": {"text/event-stream": {"schema": {"type": "string"}}}}})
def upload_ontology(request: Request, body: OntologyUploadIn, caller: AdminCaller = Depends(admin_caller),
                    archive: OntologyVersions = Depends(_versions)) -> OntologyUploadOut | StreamingResponse:
    """Archive a full YAML or Markdown revision in SQL and replace the active Chroma index."""
    if not body.markdown.strip() or len(body.markdown.encode("utf8")) > 1048576:
        raise ApiError(422, "invalid_file", "Choose a nonempty YAML or Markdown file up to 1 MiB.")
    args = (archive, body, caller.principal.user_id)
    if "text/event-stream" in request.headers.get("accept", ""):
        return StreamingResponse(_upload_events(*args), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})
    return _run_upload(*args)


async def _upload_events(archive, body, user):
    loop = asyncio.get_running_loop()
    events = asyncio.Queue()

    def send(name, data):
        loop.call_soon_threadsafe(events.put_nowait, (name, data))

    def worker():
        try:
            result = _run_upload(archive, body, user, lambda stage: send("progress", {"stage": stage}))
            send("complete", result.model_dump())
        except ApiError as exc:
            send("error", {"code": exc.code, "message": exc.message})
        except Exception:
            log.error("Ontology update could not be confirmed")
            send("error", {"message": "Update unconfirmed. Check revision history before retrying."})

    task = asyncio.create_task(asyncio.to_thread(worker))
    while True:
        try:
            name, data = await asyncio.wait_for(events.get(), timeout=10)
        except asyncio.TimeoutError:
            yield ": keepalive\n\n"
            continue
        yield f"event: {name}\ndata: {json.dumps(data)}\n\n"
        if name != "progress":
            await task
            return


def _run_upload(archive, body, user, progress=None):
    try:
        result = archive.upload(body.filename, body.markdown, user, progress=progress)
    except McpError as exc:
        raise ApiError(503, "upload_failed", "Could not confirm the ontology update.") from exc
    if result.get("status") == "invalid":
        raise ApiError(422, "invalid_ontology", "Check the YAML syntax, ontology schema and mappings. Markdown requires one fenced YAML block.")
    if result.get("status") == "busy":
        raise ApiError(409, "upload_busy", "Another ontology is being indexed. Try again later.")
    return OntologyUploadOut.model_validate(result)


@router.post("/ontology/reindex", response_model=ReindexOut)
def ontology_reindex(svc: Services = Depends(services)) -> ReindexOut:
    """The index is built and checked by the MCP server (a stale index stops it from starting), so this
    reports its state and what to run; the API cannot rebuild another service's index (D11-4)."""
    st = _ontology(svc)
    current = st.index_mode in ("full", "vector") and bool(st.index_documents)
    return ReindexOut(status="current" if current else "rebuild_required", index_mode=st.index_mode,
                      index_documents=st.index_documents, action=None if current else REINDEX_ACTION)


@router.get("/backlog", response_model=list[BacklogOut])
def backlog(status: str | None = Query(None, pattern="^(open|accepted|rejected|done)$"),
            limit: int = Query(200, ge=1, le=1000), svc: Services = Depends(services)) -> list[BacklogOut]:
    return [BacklogOut.model_validate(r, from_attributes=True) for r in svc.admin.backlog(status, limit)]


@router.patch("/backlog/{item_id}", response_model=BacklogOut)
def triage(item_id: int, body: BacklogPatchIn, caller: AdminCaller = Depends(admin_caller),
           svc: Services = Depends(services)) -> BacklogOut:
    row = svc.admin.triage(item_id, body.status, body.note, caller.principal.user_id)
    return BacklogOut.model_validate(row, from_attributes=True)


@router.get("/feedback", response_model=list[AdminFeedbackOut])
def feedback(rating: int | None = Query(None, ge=-1, le=1), limit: int = Query(200, ge=1, le=1000),
             svc: Services = Depends(services)) -> list[AdminFeedbackOut]:
    return [AdminFeedbackOut.model_validate(r, from_attributes=True) for r in svc.admin.feedback(rating, limit)]


@router.get("/sessions", response_model=list[AdminSessionOut])
def sessions(user_id: str | None = Query(None, max_length=128), limit: int = Query(200, ge=1, le=1000),
             svc: Services = Depends(services)) -> list[AdminSessionOut]:
    return [AdminSessionOut.model_validate(r) for r in svc.admin.session_metadata(user_id, limit)]


@router.post("/summaries/retry", response_model=RetryOut)
def retry_summaries(svc: Services = Depends(services)) -> RetryOut:
    """Re-run failed summaries and queue pending ones (the background workers do the work)."""
    submitted = svc.jobs.retry_failed() + [sid for sid, _ in svc.summaries.pending_jobs()
                                           if svc.jobs.submit(sid, "retry") is not None]
    return RetryOut(submitted=sorted(set(submitted)))


@router.post("/retention/purge", response_model=PurgeOut)
def purge(request: Request, svc: Services = Depends(services)) -> PurgeOut:
    r = svc.admin.purge()
    return PurgeOut(sessions=r.sessions, checkpoint_threads=r.checkpoint_threads, snapshots=r.snapshots,
                    result_dirs=r.result_dirs, retention_days=request.app.state.settings.RETENTION_DAYS)


@router.post("/eval/run", response_model=EvalOut)
def run_eval(svc: Services = Depends(services)) -> EvalOut:
    if svc.eval_runner is None:
        raise ApiError(503, "eval_not_configured", "The golden eval is not configured in this deployment.")
    return EvalOut(metrics=svc.eval_runner())
