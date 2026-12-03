"""``/admin``: admin key **and** Admin-role JWT on every route (plan.md §11a, KEY-01 – KEY-08)."""
from __future__ import annotations

import json
import logging
from pathlib import Path

from fastapi import APIRouter, Depends, Query, Request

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


@router.post("/ontology/reindex", response_model=ReindexOut)
def ontology_reindex(svc: Services = Depends(services)) -> ReindexOut:
    """The index is built and checked by the MCP server (a stale index stops it from starting), so this
    reports its state and what to run; the API cannot rebuild another service's index (D11-4)."""
    st = _ontology(svc)
    current = st.index_mode == "vector" and bool(st.index_documents)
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
