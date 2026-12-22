"""The FastAPI app (plan.md §11a): ``create_app(settings)``.

Middleware, outermost first:
* ``AuditMiddleware``: a request id for every request (``X-Request-ID``) and one ``api_audit_log`` row per
  request: actor (user id, ``admin-key:<key_id>`` or ``anonymous``), method, path (never the query string),
  status, session id. No bodies, headers or tokens (SEC-06, KEY-09).
* ``CORSMiddleware``: the UI's origin(s) only; a refused preflight gets the standard error shape (SEC-05).
* ``CatchAllMiddleware``: an unhandled exception becomes a generic 500 in the standard shape (SEC-03).
"""
from __future__ import annotations

import logging
import time
import uuid
from contextlib import asynccontextmanager
from contextvars import ContextVar
from typing import Any

from fastapi import Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.openapi.docs import get_swagger_ui_html
from fastapi.openapi.utils import get_openapi
from pydantic.json_schema import models_json_schema
from fastapi.responses import HTMLResponse, JSONResponse
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import Headers
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.middleware.cors import CORSMiddleware
from starlette.responses import Response

from nl2sql_api import __version__
from nl2sql_api.config import Settings
from nl2sql_api.db.session_models import ApiAuditLog
from nl2sql_api.rest import routes_admin, routes_v1
from nl2sql_api.rest.auth import ADMIN_KEY_HEADER, JwksCache, JwtVerifier, RateLimiter, issue_dev_token
from nl2sql_api.rest.admin_jwt import register_token_routes
from nl2sql_api.rest.deps import docs_access
from nl2sql_api.rest.errors import (
    ApiError,
    api_error_handler,
    error_body,
    error_response,
    http_error_handler,
    request_id,
    validation_error_handler,
)
from nl2sql_api.rest.schemas import EVENT_MODELS, DevTokenIn, DevTokenOut, StatusOut
from nl2sql_api.services.admin_service import NotFound
from nl2sql_api.services.chat_service import NothingToResume, SessionBusy
from nl2sql_api.services.container import Services
from nl2sql_api.services.history_service import SessionNotFound

log = logging.getLogger("nl2sql_api.rest")

TITLE = "Fabric Gold NL-to-SQL API"


class CatchAllMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next) -> Response:
        try:
            return await call_next(request)
        except Exception:  # noqa: BLE001 - logged with the stack here; never sent to the caller
            log.exception("unhandled error (request %s)", request_id(request))
            return error_response(request, 500)


class AuditMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next) -> Response:
        rid = request.state.request_id = uuid.uuid4().hex
        started = time.monotonic()
        response = await call_next(request)
        response.headers["X-Request-ID"] = rid
        session_id = (request.scope.get("path_params") or {}).get("session_id")
        row = ApiAuditLog(actor=str(getattr(request.state, "actor", None) or "anonymous")[:160],
                          method=request.method[:10], path=request.url.path[:512], status_code=response.status_code,
                          session_id=session_id[:64] if isinstance(session_id, str) else None)
        try:
            await run_in_threadpool(self._write, request.app.state.services, row)
        except Exception:  # noqa: BLE001 - the audit must not break the request; it is logged instead
            log.exception("audit write failed (request %s)", rid)
        log.info("%s %s -> %d (%d ms) rid=%s", request.method, request.url.path, response.status_code,
                 (time.monotonic() - started) * 1000, rid)
        return response

    @staticmethod
    def _write(services: Services, row: ApiAuditLog) -> None:
        with services.history.sessions.begin() as db:
            db.add(row)


_scope: ContextVar[dict[str, Any] | None] = ContextVar("cors_scope", default=None)


class ErrorShapedCORS(CORSMiddleware):
    """Starlette's CORS, with a refused preflight answered in the standard error shape (same request id as
    the ``X-Request-ID`` header the audit middleware adds)."""

    async def __call__(self, scope, receive, send) -> None:
        token = _scope.set(scope)
        try:
            await super().__call__(scope, receive, send)
        finally:
            _scope.reset(token)

    def preflight_response(self, request_headers: Headers) -> Response:
        response = super().preflight_response(request_headers)
        if response.status_code == 400:
            headers = {k: v for k, v in response.headers.items() if k.lower() not in ("content-length", "content-type")}
            state = (_scope.get() or {}).get("state") or {}
            rid = state.get("request_id") or uuid.uuid4().hex
            return JSONResponse(error_body("cors_rejected", "This origin is not allowed.", rid),
                                status_code=400, headers=headers)
        return response


def _service_errors(app: FastAPI) -> None:
    async def not_found(request: Request, exc: Exception) -> JSONResponse:
        return error_response(request, 404)

    async def busy(request: Request, exc: Exception) -> JSONResponse:
        return error_response(request, 409, "session_busy", "Another message is still being answered in this session.")

    async def nothing(request: Request, exc: Exception) -> JSONResponse:
        return error_response(request, 409, "nothing_to_resume", "This session is not waiting for an answer.")

    app.add_exception_handler(SessionNotFound, not_found)
    app.add_exception_handler(NotFound, not_found)
    app.add_exception_handler(SessionBusy, busy)
    app.add_exception_handler(NothingToResume, nothing)
    app.add_exception_handler(ApiError, api_error_handler)
    app.add_exception_handler(StarletteHTTPException, http_error_handler)
    app.add_exception_handler(RequestValidationError, validation_error_handler)


def create_app(settings: Settings, services: Services | None = None, *, jwks: JwksCache | None = None,
               start_background: bool = True) -> FastAPI:
    """``services`` defaults to ``build_services(settings)``. ``jwks`` replaces the Entra JWKS cache (tests)."""

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if start_background:
            app.state.services.start()
        try:
            yield
        finally:
            if start_background:
                app.state.services.stop()

    app = FastAPI(title=TITLE, version=__version__, lifespan=lifespan,
                  docs_url=None, redoc_url=None, openapi_url=None)  # served below, with SEC-07 rules
    if services is None:
        from nl2sql_api.services.container import build_services

        services = build_services(settings)
    app.state.settings = settings
    app.state.services = services
    app.state.verifier = JwtVerifier(settings, jwks)
    app.state.message_limiter = RateLimiter(settings.RATE_LIMIT_MESSAGES_PER_MIN)
    app.state.admin_limiter = RateLimiter(settings.RATE_LIMIT_ADMIN_PER_MIN)

    _service_errors(app)
    app.add_middleware(CatchAllMiddleware)
    app.add_middleware(ErrorShapedCORS, allow_origins=list(settings.CORS_ALLOWED_ORIGINS), allow_credentials=False,
                       allow_methods=["GET", "POST", "PATCH", "DELETE"],
                       allow_headers=["Authorization", "Content-Type", ADMIN_KEY_HEADER],
                       expose_headers=["X-Request-ID", "Retry-After"], max_age=600)
    app.add_middleware(AuditMiddleware)

    app.include_router(routes_v1.router)
    app.include_router(routes_admin.router)

    # ------------------------------------------------------------------ public
    @app.get("/health", response_model=StatusOut, tags=["public"])
    def health() -> StatusOut:
        """Liveness: the process answers."""
        return StatusOut(status="ok")

    @app.get("/ready", response_model=StatusOut, tags=["public"],
             responses={503: {"description": "Not ready (no details)"}})
    def ready(request: Request) -> Any:
        """Readiness: the context DB has the current schema and the MCP server reports its ontology index."""
        if request.app.state.services.admin.ready():
            return StatusOut(status="ready")
        return error_response(request, 503, "not_ready", "The service is not ready.")

    if settings.single_user:
        register_token_routes(app, settings)
        app.include_router(routes_v1.router, prefix="/api")
        app.include_router(routes_admin.router, prefix="/api/v1")

    if settings.dev_token_route_enabled:  # JWT-13: the route does not exist in azure
        @app.post("/auth/dev-token", response_model=DevTokenOut, tags=["auth"])
        def dev_token(body: DevTokenIn) -> DevTokenOut:
            """local only: an HS256 token for ``user_id`` (and optionally the Admin role)."""
            return DevTokenOut(access_token=issue_dev_token(settings, body.user_id, list(body.roles), body.ttl_s),
                               expires_in=body.ttl_s)

    def openapi_with_events() -> dict[str, Any]:
        """The OpenAPI document plus ``x-sse-events``: the JSON schema of every streamed event's ``data``
        (the UI's contract for ``POST /messages`` and ``/resume``)."""
        if app.openapi_schema is None:
            spec = get_openapi(title=app.title, version=app.version, routes=app.routes)
            _, defs = models_json_schema([(m, "serialization") for m in EVENT_MODELS.values()],
                                         ref_template="#/components/schemas/{model}")
            schemas = spec.setdefault("components", {}).setdefault("schemas", {})
            for name, schema in defs.get("$defs", {}).items():
                schemas.setdefault(name, schema)
            spec["x-sse-events"] = {event: {"$ref": f"#/components/schemas/{model.__name__}"}
                                    for event, model in EVENT_MODELS.items()}
            app.openapi_schema = spec
        return app.openapi_schema

    app.openapi = openapi_with_events  # type: ignore[method-assign]

    # ------------------------------------------------------------------ docs (SEC-07)
    @app.get("/openapi.json", include_in_schema=False, dependencies=[Depends(docs_access)])
    def openapi_json() -> JSONResponse:
        return JSONResponse(app.openapi())

    @app.get("/docs", include_in_schema=False, dependencies=[Depends(docs_access)])
    def docs() -> HTMLResponse:
        return get_swagger_ui_html(openapi_url="/openapi.json", title=f"{TITLE} - docs")

    return app
