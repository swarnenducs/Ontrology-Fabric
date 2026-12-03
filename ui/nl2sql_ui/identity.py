"""Who the UI is acting for (plan_ui.md §7).

local: one developer, ``UI_LOCAL_USER``. The UI asks the API's ``POST /auth/dev-token`` for an HS256 token and
renews it shortly before it expires (or when the API refuses it).

azure: Entra ID through App Service / Container Apps authentication ("Easy Auth"). The platform signs the user
in and forwards the user's access token for the API in ``X-MS-TOKEN-AAD-ACCESS-TOKEN`` (Easy Auth token
store, with the API's scope in the login parameters). The UI forwards that token and never mints one. No
token means the request did not come through the authenticated ingress: nothing is shown but "sign in".
"""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable

import httpx

from nl2sql_ui.config import Settings

EASY_AUTH_TOKEN = "x-ms-token-aad-access-token"
EASY_AUTH_NAME = "x-ms-client-principal-name"
SIGN_IN_PATH = "/.auth/login/aad?post_login_redirect_uri=/"


class NotSignedIn(Exception):
    """azure: the request carries no Easy Auth token."""


@dataclass
class DevTokens:
    """local: a dev token for ``user_id``, renewed ``renew_before_s`` before it expires."""

    base_url: str
    user_id: str
    transport: httpx.BaseTransport | None = None
    ttl_s: int = 3600
    renew_before_s: int = 120
    clock: Callable[[], float] = time.time
    _token: str | None = None
    _expires_at: float = 0.0
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def _fetch(self) -> None:
        with httpx.Client(base_url=self.base_url, transport=self.transport, timeout=30.0) as http:
            r = http.post("/auth/dev-token", json={"user_id": self.user_id, "ttl_s": self.ttl_s})
            r.raise_for_status()
            body = r.json()
        self._token = body["access_token"]
        self._expires_at = self.clock() + int(body["expires_in"])

    def token(self) -> str:
        with self._lock:
            if self._token is None or self.clock() >= self._expires_at - self.renew_before_s:
                self._fetch()
            return self._token  # type: ignore[return-value]

    def renew(self) -> bool:
        """Called after a 401: fetch a new token; True when the request should be retried."""
        with self._lock:
            self._token = None
            try:
                self._fetch()
            except httpx.HTTPError:
                return False
            return True


@dataclass(frozen=True)
class Identity:
    display_name: str
    token: Callable[[], str]
    renew: Callable[[], bool] | None = None


def resolve(settings: Settings, request: Any | None, dev_tokens: DevTokens | None) -> Identity:
    """The caller of one UI event. ``request`` is the ``gr.Request`` (headers of the browser's request)."""
    if settings.dev_login:
        assert dev_tokens is not None, "local mode needs DevTokens"
        return Identity(settings.UI_LOCAL_USER, dev_tokens.token, dev_tokens.renew)
    headers = getattr(request, "headers", None) or {}
    token = headers.get(EASY_AUTH_TOKEN) if hasattr(headers, "get") else None
    if not token:
        raise NotSignedIn()
    name = headers.get(EASY_AUTH_NAME) or "signed-in user"
    return Identity(str(name), lambda: token)
