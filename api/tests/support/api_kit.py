"""The REST app over the workflow kit: stub LLM, fake MCP, a migrated SQLite context store, and a
``TestClient``. ``app_settings`` lets the app run as ``azure`` (JWT / admin rules) over the local stores; the
Entra JWKS endpoint is a stub that counts its fetches."""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

from fastapi import FastAPI
from fastapi.testclient import TestClient

from nl2sql_api.config import Settings
from nl2sql_api.rest.app import create_app
from nl2sql_api.rest.auth import ADMIN_KEY_HEADER, JwksCache, entra_jwks_url
from nl2sql_api.rest.schemas import EVENT_MODELS
from tests.support.tokens import TokenFactory
from tests.support.workflow_kit import Kit, make_kit

TERMINAL = {"answer", "clarification", "not_documented", "error"}


@dataclass
class JwksStub:
    doc: dict[str, Any]
    urls: list[str] = field(default_factory=list)

    def __call__(self, url: str) -> dict[str, Any]:
        self.urls.append(url)
        return self.doc


@dataclass
class ApiKit:
    kit: Kit
    app: FastAPI
    client: TestClient
    tokens: TokenFactory
    jwks: JwksCache | None = None

    def user(self, user_id: str = "user_a", **kw: Any) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.tokens.valid(user_id, **kw)}"}

    def admin(self, key: str, user_id: str = "admin_user") -> dict[str, str]:
        return {ADMIN_KEY_HEADER: key, "Authorization": f"Bearer {self.tokens.admin(user_id)}"}

    def new_session(self, user_id: str = "user_a", title: str | None = None) -> str:
        r = self.client.post("/v1/sessions", json={"title": title} if title else None, headers=self.user(user_id))
        assert r.status_code == 201, r.text
        return r.json()["session_id"]

    def send(self, sid: str, text: str, user_id: str = "user_a", **body: Any) -> list[tuple[str, dict]]:
        r = self.client.post(f"/v1/sessions/{sid}/messages", json={"text": text, **body}, headers=self.user(user_id))
        assert r.status_code == 200, r.text
        assert r.headers["content-type"].startswith("text/event-stream")
        return parse_sse(r.text)

    def ask(self, sid: str, text: str, user_id: str = "user_a") -> dict:
        """Send and return the terminal event's data."""
        events = self.send(sid, text, user_id)
        return next(d for e, d in events if e in TERMINAL)


def parse_sse(text: str) -> list[tuple[str, dict]]:
    """Events as (name, data); every data block must be one JSON object valid for its event model."""
    out: list[tuple[str, dict]] = []
    for block in text.strip().split("\n\n"):
        lines = dict(line.split(": ", 1) for line in block.splitlines())
        name, data = lines["event"], json.loads(lines["data"])
        EVENT_MODELS[name].model_validate(data)
        out.append((name, data))
    return out


def make_api(settings: Settings, tokens: TokenFactory, *, app_settings: Settings | None = None,
             jwks_doc: dict[str, Any] | None = None, llm=None, mcp=None) -> ApiKit:
    kit = make_kit(settings, llm=llm, mcp=mcp)
    app_settings = app_settings or kit.settings
    jwks = None
    if app_settings.is_azure:
        jwks = JwksCache(entra_jwks_url(app_settings.ENTRA_TENANT_ID or ""), fetch=JwksStub(jwks_doc or {"keys": []}),
                         min_interval_s=app_settings.JWKS_REFRESH_MIN_INTERVAL_S)
    app = create_app(app_settings, kit.services, jwks=jwks, start_background=False)
    return ApiKit(kit, app, TestClient(app, raise_server_exceptions=False), tokens, jwks)
