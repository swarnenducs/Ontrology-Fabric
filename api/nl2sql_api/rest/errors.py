"""One error shape for every 4xx / 5xx: ``{"error": {"code", "message", "request_id"}}`` (SEC-03).

Messages are written here, never copied from exceptions, so no stack trace, file path, SQL text or database
message reaches a caller. Validation errors name the fields that failed, not the values sent.
"""
from __future__ import annotations

import uuid
from typing import Any

from fastapi import Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

_STATUS_CODES = {400: "bad_request", 401: "unauthorized", 403: "forbidden", 404: "not_found",
                 405: "method_not_allowed", 409: "conflict", 413: "too_large", 415: "unsupported_media_type",
                 422: "validation_error", 429: "rate_limited", 500: "internal_error", 503: "unavailable"}
_STATUS_MESSAGES = {400: "The request is not valid.", 401: "Authentication is required.",
                    403: "You are not allowed to do this.", 404: "Not found.",
                    405: "This method is not allowed here.", 409: "The request conflicts with the current state.",
                    429: "Too many requests. Please wait and try again.",
                    500: "Something went wrong on our side.", 503: "The service is not available right now."}


class ApiError(Exception):
    """Raised by routes and dependencies; ``message`` must be safe to show to the caller."""

    def __init__(self, status: int, code: str | None = None, message: str | None = None,
                 headers: dict[str, str] | None = None) -> None:
        self.status = status
        self.code = code or _STATUS_CODES.get(status, "error")
        self.message = message or _STATUS_MESSAGES.get(status, "The request failed.")
        self.headers = headers or {}
        super().__init__(self.code)


def request_id(request: Request) -> str:
    """The id of this request (also the ``X-Request-ID`` response header)."""
    rid = getattr(request.state, "request_id", None)
    if rid is None:
        rid = request.state.request_id = uuid.uuid4().hex
    return rid


def error_body(code: str, message: str, rid: str) -> dict[str, Any]:
    return {"error": {"code": code, "message": message, "request_id": rid}}


def error_response(request: Request, status: int, code: str | None = None, message: str | None = None,
                   headers: dict[str, str] | None = None) -> JSONResponse:
    e = ApiError(status, code, message, headers)
    return JSONResponse(error_body(e.code, e.message, request_id(request)), status_code=status, headers=e.headers)


async def api_error_handler(request: Request, exc: ApiError) -> JSONResponse:
    return error_response(request, exc.status, exc.code, exc.message, exc.headers)


async def http_error_handler(request: Request, exc: StarletteHTTPException) -> JSONResponse:
    # Starlette's own 404 / 405: the generic message, never ``exc.detail``.
    return error_response(request, exc.status_code, headers=dict(exc.headers or {}))


async def validation_error_handler(request: Request, exc: RequestValidationError) -> JSONResponse:
    fields = sorted({".".join(str(p) for p in err.get("loc", ()) if p not in ("body", "query", "path"))
                     for err in exc.errors()} - {""})
    message = "Invalid request" + (f": check {', '.join(fields[:8])}." if fields else ".")
    return error_response(request, 422, "validation_error", message)
