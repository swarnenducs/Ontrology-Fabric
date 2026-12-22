"""Agentic-API compatible token contract for the single-user application."""
from datetime import datetime, timezone
import hmac
import re
import secrets
import time
from typing import Literal

import jwt
from fastapi import Body, FastAPI, Header, Query, Request, Response
from pydantic import BaseModel, Field, SecretStr

from nl2sql_api.config import Settings
from nl2sql_api.rest.auth import ADMIN_KEY_HEADER, RateLimiter, rate_limited
from nl2sql_api.rest.errors import ApiError

ISSUER = "ipp_agentic_api"
AUDIENCE = "ipp-admin"
TOKEN_TYPE = "admin_access"
PATH = "/api/v1/admin/token"
USER_ID_PATTERN = r"^[A-Za-z0-9_.@-]{1,128}$"
_LOCAL_SECRET = secrets.token_urlsafe(48)


class AdminTokenRequest(BaseModel):
    user_id: str | None = Field(None, pattern=USER_ID_PATTERN)
    secret: SecretStr | None = Field(None, description="Admin API key for token issuance")
    admin_key: SecretStr | None = None
    ttl_seconds: int | None = Field(None, ge=60, le=604800)


class AdminTokenResponse(BaseModel):
    access_token: str
    token_type: Literal["Bearer"] = "Bearer"
    expires_in: int
    expires_at: str
    token_header: str = "Authorization: Bearer <access_token>  or  X-Admin-Api-Key: <access_token>"


def signing_secret(settings: Settings) -> str:
    if settings.ADMIN_JWT_SECRET:
        return settings.ADMIN_JWT_SECRET.get_secret_value().strip()
    if settings.is_local:
        return _LOCAL_SECRET
    raise RuntimeError("Missing ADMIN_JWT_SECRET")


def verify_admin_jwt(token: str, settings: Settings) -> str:
    claims = jwt.decode(token, signing_secret(settings), algorithms=["HS256"], audience=AUDIENCE, issuer=ISSUER,
                        options={"require": ["iss", "aud", "sub", "typ", "iat", "nbf", "exp", "jti"]})
    if claims["sub"] != "admin" or claims["typ"] != TOKEN_TYPE:
        raise jwt.InvalidTokenError("Wrong token type")
    owner = claims.get("user_id", settings.DEFAULT_USER_ID)
    if not isinstance(owner, str) or not re.fullmatch(USER_ID_PATTERN, owner):
        raise jwt.InvalidTokenError("Invalid session owner")
    return owner


def register_token_routes(app: FastAPI, settings: Settings) -> None:
    limit = RateLimiter(60)
    expected = settings.ADMIN_API_KEY.get_secret_value().strip() if settings.ADMIN_API_KEY else ""

    def mint(request: Request, response: Response, key: str, ttl_seconds: int | None, user_id: str | None = None):
        retry = limit.hit(request.client.host if request.client else "unknown")
        if retry is not None:
            raise rate_limited(retry)
        if expected and not hmac.compare_digest(expected.encode(), key.strip().encode()):
            raise ApiError(401, "admin_key_required", "Enter a valid admin API key.")
        now = int(time.time())
        ttl = ttl_seconds or settings.ADMIN_TOKEN_TTL_SECONDS
        claims = dict(iss=ISSUER, aud=AUDIENCE, sub="admin", typ=TOKEN_TYPE, iat=now, nbf=now,
                      exp=now + ttl, jti=secrets.token_urlsafe(16))
        if user_id:
            claims["user_id"] = user_id
        response.headers["Cache-Control"] = "no-store"
        return AdminTokenResponse(access_token=jwt.encode(claims, signing_secret(settings), algorithm="HS256"),
                                  expires_in=ttl, expires_at=datetime.fromtimestamp(now + ttl, timezone.utc)
                                  .isoformat().replace("+00:00", "Z"))

    @app.post(PATH, response_model=AdminTokenResponse)
    def issue_admin_token(request: Request, response: Response,
                          body: AdminTokenRequest = Body(default_factory=AdminTokenRequest),
                          key: str | None = Header(None, alias=ADMIN_KEY_HEADER)):
        """Exchange the configured key for a signed admin access token."""
        supplied = body.secret if body.secret is not None else body.admin_key
        if body.secret is not None and (key is not None or body.admin_key is not None):
            raise ApiError(400, "ambiguous_credentials", "Send secret alone or use one legacy key option.")
        credential = key or (supplied.get_secret_value() if supplied else "")
        return mint(request, response, credential, body.ttl_seconds, body.user_id)

    @app.get(PATH, response_model=AdminTokenResponse)
    def issue_admin_token_get(request: Request, response: Response,
                              ttl_seconds: int | None = Query(None, ge=60, le=604800),
                              key: str | None = Header(None, alias=ADMIN_KEY_HEADER)):
        return mint(request, response, key or "", ttl_seconds)
