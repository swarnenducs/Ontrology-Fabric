"""The UI's only way to the system: the REST API (plan.md §11a) over httpx, with the user's JWT.

Every non-2xx answer becomes an ``ApiError`` carrying the API's ``{"error": {code, message, request_id}}``;
a 401 is an ``AuthExpired``, which the caller turns into "sign in again" (never a raw 401, UI-06). Chat
turns are Server-Sent Events, read line by line as they arrive.
"""
from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import Any

import httpx


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str, request_id: str | None = None) -> None:
        super().__init__(f"{status} {code}: {message}")
        self.status = status
        self.code = code
        self.message = message
        self.request_id = request_id


class AuthExpired(ApiError):
    """The token was refused (expired, revoked or missing)."""


@dataclass(frozen=True)
class Download:
    content: bytes
    file_name: str
    content_type: str


def _error(response: httpx.Response) -> ApiError:
    try:
        err = response.json()["error"]
        code, message, rid = str(err["code"]), str(err["message"]), err.get("request_id")
    except (ValueError, KeyError, TypeError):
        code, message, rid = "error", "The service answered unexpectedly.", None
    cls = AuthExpired if response.status_code == 401 else ApiError
    return cls(response.status_code, code, message, rid)


def parse_sse(lines: Iterator[str]) -> Iterator[tuple[str, dict[str, Any]]]:
    """``event:`` / ``data:`` blocks separated by blank lines -> (event, data)."""
    event, data = None, []
    for line in lines:
        if not line.strip():
            if event is not None:
                yield event, json.loads("\n".join(data) or "{}")
            event, data = None, []
        elif line.startswith("event:"):
            event = line[6:].strip()
        elif line.startswith("data:"):
            data.append(line[5:].lstrip())
    if event is not None:
        yield event, json.loads("\n".join(data) or "{}")


class ApiClient:
    """One client per caller identity. ``token`` returns the current bearer token; ``on_auth_failure`` (local
    dev tokens) may renew it, after which a refused request is retried once."""

    def __init__(self, base_url: str, token: Callable[[], str], *, timeout_s: float = 120.0,
                 transport: httpx.BaseTransport | None = None,
                 on_auth_failure: Callable[[], bool] | None = None) -> None:
        self.token = token
        self.on_auth_failure = on_auth_failure
        self.http = httpx.Client(base_url=base_url.rstrip("/"), timeout=timeout_s, transport=transport)

    def close(self) -> None:
        self.http.close()

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.token()}"}

    def _send(self, method: str, path: str, **kw: Any) -> httpx.Response:
        for attempt in (1, 2):
            r = self.http.request(method, path, headers=self._headers(), **kw)
            if r.status_code == 401 and attempt == 1 and self.on_auth_failure and self.on_auth_failure():
                continue
            if r.status_code >= 400:
                raise _error(r)
            return r
        raise AssertionError("unreachable")

    def _json(self, method: str, path: str, **kw: Any) -> Any:
        return self._send(method, path, **kw).json()

    # ------------------------------------------------------------------ reads
    def probe_connections(self) -> dict[str, bool]:
        """Public liveness/readiness (no admin key). ``api`` = ``/health``; ``mcp`` = ``/ready``
        (API is up and can reach the MCP ontology index)."""
        api_ok = False
        mcp_ok = False
        try:
            api_ok = self.http.get("/health").status_code == 200
        except httpx.HTTPError:
            api_ok = False
        try:
            mcp_ok = self.http.get("/ready").status_code == 200
        except httpx.HTTPError:
            mcp_ok = False
        return {"api": api_ok, "mcp": mcp_ok}

    def me(self) -> dict[str, Any]:
        return self._json("GET", "/v1/me")

    def list_sessions(self, q: str | None = None, page_size: int = 50, page: int = 1) -> dict[str, Any]:
        params: dict[str, Any] = {"page_size": page_size, "page": page}
        if q:
            params["q"] = q
        return self._json("GET", "/v1/sessions", params=params)

    def get_session(self, session_id: str) -> dict[str, Any]:
        return self._json("GET", f"/v1/sessions/{session_id}")

    def messages(self, session_id: str) -> dict[str, Any]:
        return self._json("GET", f"/v1/sessions/{session_id}/messages")

    def context(self, session_id: str) -> dict[str, Any]:
        return self._json("GET", f"/v1/sessions/{session_id}/context")

    def turn(self, session_id: str, request_id: str) -> dict[str, Any]:
        """Persisted turn audit + underlying LLM/MCP call log."""
        return self._json("GET", f"/v1/sessions/{session_id}/turns/{request_id}")

    def result(self, session_id: str, request_id: str, limit: int = 500,
               page: int | None = None, page_size: int | None = None) -> dict[str, Any]:
        params: dict[str, Any] = {"limit": limit}
        if page is not None:
            params["page"] = page
        if page_size is not None:
            params["page_size"] = page_size
        return self._json("GET", f"/v1/sessions/{session_id}/results/{request_id}", params=params)

    def result_download(self, session_id: str, request_id: str, fmt: str = "csv") -> Download:
        r = self._send("GET", f"/v1/sessions/{session_id}/results/{request_id}/download",
                       params={"format": fmt})
        name = f"{request_id}.{fmt}"
        disposition = r.headers.get("content-disposition", "")
        if "filename=" in disposition:
            name = disposition.split("filename=", 1)[1].split(";")[0].strip().strip('"')
        return Download(r.content, name, r.headers.get("content-type", "application/octet-stream"))

    def download(self, file_id: str) -> Download:
        r = self._send("GET", f"/v1/exports/{file_id}")
        name = "report"
        disposition = r.headers.get("content-disposition", "")
        if "filename=" in disposition:
            name = disposition.split("filename=", 1)[1].split(";")[0].strip().strip('"')
        return Download(r.content, name, r.headers.get("content-type", "application/octet-stream"))

    # ------------------------------------------------------------------ writes
    def create_session(self, title: str | None = None) -> dict[str, Any]:
        return self._json("POST", "/v1/sessions", json={"title": title} if title else None)

    def delete_session(self, session_id: str) -> None:
        self._send("DELETE", f"/v1/sessions/{session_id}")

    def end(self, session_id: str) -> dict[str, Any]:
        return self._json("POST", f"/v1/sessions/{session_id}/end")

    def export(self, session_id: str, fmt: str, request_ids: list[str] | None = None) -> dict[str, Any]:
        body: dict[str, Any] = {"format": fmt}
        if request_ids:
            body["request_ids"] = request_ids
        return self._json("POST", f"/v1/sessions/{session_id}/exports", json=body)

    def feedback(self, session_id: str, request_id: str, rating: int, comment: str | None = None) -> dict[str, Any]:
        body: dict[str, Any] = {"request_id": request_id, "rating": rating}
        if comment:
            body["comment"] = comment
        return self._json("POST", f"/v1/sessions/{session_id}/feedback", json=body)

    # ------------------------------------------------------------------ streamed turns
    def _stream(self, path: str, body: dict[str, Any]) -> Iterator[tuple[str, dict[str, Any]]]:
        for attempt in (1, 2):
            with self.http.stream("POST", path, json=body, headers=self._headers()) as r:
                if r.status_code == 401 and attempt == 1 and self.on_auth_failure and self.on_auth_failure():
                    continue
                if r.status_code >= 400:
                    r.read()
                    raise _error(r)
                yield from parse_sse(r.iter_lines())
                return

    def send(self, session_id: str, text: str) -> Iterator[tuple[str, dict[str, Any]]]:
        return self._stream(f"/v1/sessions/{session_id}/messages", {"text": text})

    def resume(self, session_id: str, answer: str) -> Iterator[tuple[str, dict[str, Any]]]:
        return self._stream(f"/v1/sessions/{session_id}/resume", {"answer": answer})
