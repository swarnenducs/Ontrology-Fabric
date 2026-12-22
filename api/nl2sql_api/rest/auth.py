"""Who is calling (plan.md §11a).

* Default mode users: ``Authorization: Bearer <JWT>`` only (a token in the query string is ignored, JWT-14).
  local: HS256 signed with ``JWT_DEV_SECRET`` (``POST /auth/dev-token``); ``user_id`` = ``sub``.
  azure: Entra ID RS256 access tokens. The signing key comes from the tenant's JWKS (cached; an unknown
  ``kid`` refreshes it at most once per ``JWKS_REFRESH_MIN_INTERVAL_S``, JWT-11); ``iss``, ``aud``,
  ``exp``/``nbf`` (``JWT_LEEWAY_S``) and ``tid`` are checked; ``user_id`` = ``oid``. The default Azure mode accepts RS256 only.
* single_user: Agentic admin JWT via Bearer or X-Admin-Api-Key. Signed history owner.
* Default mode admins: ``X-Admin-API-Key`` **and** a JWT with the ``Admin`` role. Keys are configured only as SHA-256
  hashes with a ``key_id``; the presented key is hashed and compared with ``hmac.compare_digest`` against
  every configured hash (KEY-10). The audit actor is ``admin-key:<key_id>``; the key is never stored.
"""
from __future__ import annotations

import hashlib
import hmac
import logging
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Callable

import jwt
from fastapi import Request

from nl2sql_api.config import AdminKeyHash, Settings
from nl2sql_api.rest.errors import ApiError

log = logging.getLogger("nl2sql_api.auth")

ADMIN_ROLE = "Admin"
ADMIN_KEY_HEADER = "X-Admin-API-Key"
_MAX_USER_ID = 128


@dataclass(frozen=True)
class Principal:
    user_id: str
    roles: frozenset[str] = frozenset()

    @property
    def is_admin(self) -> bool:
        return ADMIN_ROLE in self.roles


@dataclass(frozen=True)
class AdminCaller:
    key_id: str
    principal: Principal

    @property
    def actor(self) -> str:
        return f"admin-key:{self.key_id}"


class InvalidToken(Exception):
    """Any reason a token is refused. Callers answer a plain 401; the reason is only logged."""


# ------------------------------------------------------------------------------------ JWKS
def entra_issuer(tenant_id: str) -> str:
    return f"https://login.microsoftonline.com/{tenant_id}/v2.0"


def entra_jwks_url(tenant_id: str) -> str:
    return f"https://login.microsoftonline.com/{tenant_id}/discovery/v2.0/keys"


def http_fetch_json(url: str) -> dict[str, Any]:  # pragma: no cover - network; tests inject a fetcher
    import httpx

    response = httpx.get(url, timeout=10.0)
    response.raise_for_status()
    return response.json()


@dataclass
class JwksCache:
    """Signing keys by ``kid``. A miss refetches the document only if the last fetch is older than
    ``min_interval_s`` (no fetch storm from tokens with made-up ``kid`` values)."""

    url: str
    fetch: Callable[[str], dict[str, Any]] = http_fetch_json
    min_interval_s: float = 300.0
    clock: Callable[[], float] = time.monotonic
    fetches: int = 0
    _keys: dict[str, Any] = field(default_factory=dict)
    _fetched_at: float | None = None
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def _refresh(self) -> None:
        self._fetched_at = self.clock()
        self.fetches += 1
        try:
            doc = self.fetch(self.url)
        except Exception as exc:  # noqa: BLE001 - keep the old keys; the token is refused if its kid is unknown
            log.warning("JWKS fetch failed: %s", type(exc).__name__)
            return
        keys: dict[str, Any] = {}
        for jwk in doc.get("keys", []):
            if jwk.get("kty") != "RSA" or not jwk.get("kid") or jwk.get("use", "sig") != "sig":
                continue
            try:
                keys[jwk["kid"]] = jwt.PyJWK(jwk, algorithm="RS256").key
            except jwt.PyJWTError:
                continue
        if keys:
            self._keys = keys

    def key(self, kid: str) -> Any | None:
        with self._lock:
            if kid not in self._keys and (
                    self._fetched_at is None or self.clock() - self._fetched_at >= self.min_interval_s):
                self._refresh()
            return self._keys.get(kid)


# ------------------------------------------------------------------------------------ JWT
class JwtVerifier:
    def __init__(self, settings: Settings, jwks: JwksCache | None = None) -> None:
        self.s = settings
        if settings.is_local or settings.single_user:
            self.jwks = None
        else:
            tenant = settings.ENTRA_TENANT_ID or ""
            self.jwks = jwks or JwksCache(entra_jwks_url(tenant), min_interval_s=settings.JWKS_REFRESH_MIN_INTERVAL_S)

    def verify(self, token: str) -> Principal:
        try:
            if self.s.single_user:
                from nl2sql_api.rest.admin_jwt import verify_admin_jwt

                owner = verify_admin_jwt(token, self.s)
                return Principal(owner, frozenset({ADMIN_ROLE}))
            else:
                claims = self._local(token) if self.s.is_local else self._entra(token)
        except InvalidToken:
            raise
        except jwt.PyJWTError as exc:
            raise InvalidToken(type(exc).__name__) from exc
        user_id = claims.get("sub") if self.s.is_local else claims.get("oid")
        if not isinstance(user_id, str) or not 0 < len(user_id) <= _MAX_USER_ID:
            raise InvalidToken("no user id")
        roles = claims.get("roles") or []
        return Principal(user_id, frozenset(r for r in roles if isinstance(r, str)) if isinstance(roles, list)
                         else frozenset())

    def _local(self, token: str) -> dict[str, Any]:
        secret = self.s.JWT_DEV_SECRET.get_secret_value() if self.s.JWT_DEV_SECRET else ""
        return jwt.decode(token, secret, algorithms=list(self.s.accepted_jwt_algorithms), audience=self.s.API_AUDIENCE,
                          issuer=self.s.JWT_LOCAL_ISSUER, leeway=self.s.JWT_LEEWAY_S,
                          options={"require": ["exp", "iss", "aud", "sub"]})

    def _entra(self, token: str) -> dict[str, Any]:
        header = jwt.get_unverified_header(token)
        if header.get("alg") not in self.s.accepted_jwt_algorithms:
            raise InvalidToken(f"algorithm {header.get('alg')!r}")
        kid = header.get("kid")
        key = self.jwks.key(kid) if isinstance(kid, str) and self.jwks is not None else None
        if key is None:
            raise InvalidToken("unknown kid")
        tenant = self.s.ENTRA_TENANT_ID or ""
        claims = jwt.decode(token, key, algorithms=list(self.s.accepted_jwt_algorithms), audience=self.s.API_AUDIENCE,
                            issuer=entra_issuer(tenant), leeway=self.s.JWT_LEEWAY_S,
                            options={"require": ["exp", "nbf", "iss", "aud", "oid", "tid"]})
        if claims.get("tid") != tenant:
            raise InvalidToken("tenant")
        return claims


def issue_dev_token(settings: Settings, user_id: str, roles: list[str], ttl_s: int) -> str:
    """local only: what ``POST /auth/dev-token`` returns."""
    if not settings.dev_token_route_enabled or settings.JWT_DEV_SECRET is None:
        raise RuntimeError("dev tokens exist only when APP_ENV=local")
    now = int(time.time())
    claims: dict[str, Any] = {"iss": settings.JWT_LOCAL_ISSUER, "aud": settings.API_AUDIENCE, "sub": user_id,
                              "iat": now, "nbf": now, "exp": now + ttl_s}
    if roles:
        claims["roles"] = roles
    return jwt.encode(claims, settings.JWT_DEV_SECRET.get_secret_value(), algorithm="HS256")


def bearer_token(request: Request) -> str | None:
    """The token from the ``Authorization`` header only; never from the query string or cookies."""
    raw = request.headers.get("authorization") or ""
    scheme, _, token = raw.strip().partition(" ")
    token = token.strip()
    if scheme.lower() != "bearer" or not token or " " in token:
        return None
    return token


# ------------------------------------------------------------------------------------ admin key
def match_admin_key(keys: tuple[AdminKeyHash, ...], presented: str | None) -> AdminKeyHash | None:
    """The configured key whose hash matches ``presented``. Every hash is compared in constant time, and the
    loop never stops early, so timing does not reveal which key (or how much of one) matched."""
    if not presented:
        return None
    digest = hashlib.sha256(presented.encode("utf-8")).hexdigest()
    found: AdminKeyHash | None = None
    for k in keys:
        if hmac.compare_digest(digest, k.sha256_hex) and found is None:
            found = k
    return found


# ------------------------------------------------------------------------------------ rate limits
class RateLimiter:
    """At most ``per_minute`` hits per key in any 60 s window (in process; see IMPLEMENTATION_NOTES D11)."""

    def __init__(self, per_minute: int, clock: Callable[[], float] = time.monotonic) -> None:
        self.per_minute = per_minute
        self.clock = clock
        self._hits: dict[str, deque[float]] = {}
        self._lock = threading.Lock()

    def hit(self, key: str) -> int | None:
        """Record a hit. ``None`` when allowed, else the seconds to wait (``Retry-After``)."""
        now = self.clock()
        with self._lock:
            q = self._hits.setdefault(key, deque())
            while q and now - q[0] >= 60.0:
                q.popleft()
            if len(q) >= self.per_minute:
                return max(1, int(60.0 - (now - q[0])) + 1)
            q.append(now)
            return None


def rate_limited(retry_after: int) -> ApiError:
    return ApiError(429, headers={"Retry-After": str(retry_after)})
