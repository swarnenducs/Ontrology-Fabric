"""FastAPI dependencies: the services, the calling user, the calling admin."""
from __future__ import annotations

import logging

from fastapi import Request

from nl2sql_api.rest.auth import (
    ADMIN_KEY_HEADER,
    AdminCaller,
    InvalidToken,
    Principal,
    bearer_token,
    match_admin_key,
    rate_limited,
)
from nl2sql_api.rest.errors import ApiError
from nl2sql_api.services.container import Services

log = logging.getLogger("nl2sql_api.auth")

_BEARER = {"WWW-Authenticate": "Bearer"}


def services(request: Request) -> Services:
    return request.app.state.services


def _principal(request: Request) -> Principal:
    token = bearer_token(request)
    if token is None and request.app.state.settings.single_user:
        token = request.headers.get(ADMIN_KEY_HEADER)
    if token is None:
        raise ApiError(401, message="A bearer token is required.", headers=_BEARER)
    try:
        return request.app.state.verifier.verify(token)
    except InvalidToken as exc:
        log.info("token refused: %s", exc)  # the reason only, never the token
        raise ApiError(401, message="The access token is not valid.",
                       headers={"WWW-Authenticate": 'Bearer error="invalid_token"'}) from None


def current_user(request: Request) -> Principal:
    """``/v1``: a valid user JWT. An admin key grants nothing here (KEY-06)."""
    principal = _principal(request)
    request.state.actor = principal.user_id
    return principal


def admin_caller(request: Request) -> AdminCaller:
    """Agentic mode accepts the exchanged admin JWT. Default mode requires key and Admin role."""
    if request.app.state.settings.single_user:
        principal = current_user(request)
        retry = request.app.state.admin_limiter.hit(principal.user_id)
        if retry is not None:
            raise rate_limited(retry)
        return AdminCaller("jwt", principal)
    key = match_admin_key(request.app.state.settings.admin_keys, request.headers.get(ADMIN_KEY_HEADER))
    if key is None:
        raise ApiError(401, message="Admin credentials are required.")
    request.state.actor = f"admin-key:{key.key_id}"
    retry = request.app.state.admin_limiter.hit(key.key_id)
    if retry is not None:
        raise rate_limited(retry)
    principal = _principal(request)
    if not principal.is_admin:
        raise ApiError(403, message="The Admin role is required.")
    return AdminCaller(key.key_id, principal)


def docs_access(request: Request) -> None:
    """``/docs`` and ``/openapi.json``: open in local, admin-only in azure (SEC-07)."""
    if not request.app.state.settings.docs_public:
        admin_caller(request)
