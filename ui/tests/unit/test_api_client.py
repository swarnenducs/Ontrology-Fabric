"""The REST client: error shape, SSE parsing, token renewal after a 401 (UI-06)."""
from __future__ import annotations

import httpx
import pytest

from nl2sql_ui.api_client import ApiClient, ApiError, AuthExpired, parse_sse

pytestmark = [pytest.mark.env_local, pytest.mark.gate_pr]


def client(handler, **kw) -> ApiClient:
    return ApiClient("http://api.test", lambda: "tok", transport=httpx.MockTransport(handler), **kw)


def test_errors_carry_the_api_message() -> None:
    def handler(request):
        return httpx.Response(409, json={"error": {"code": "session_busy", "message": "Busy.", "request_id": "r"}})

    with pytest.raises(ApiError) as e:
        client(handler).end("s1")
    assert (e.value.status, e.value.code, e.value.message, e.value.request_id) == (409, "session_busy", "Busy.", "r")


def test_unexpected_error_bodies_are_not_shown() -> None:
    with pytest.raises(ApiError) as e:
        client(lambda r: httpx.Response(502, text="<html>Bad gateway at 10.0.0.5</html>")).me()
    assert e.value.message == "The service answered unexpectedly." and "10.0.0.5" not in str(e.value)


def test_401_is_auth_expired_and_renewal_retries_once() -> None:
    tokens, seen = iter(["old", "new"]), []
    current = {"t": next(tokens)}

    def handler(request):
        seen.append(request.headers["authorization"])
        if request.headers["authorization"] != "Bearer new":
            return httpx.Response(401, json={"error": {"code": "unauthorized", "message": "x", "request_id": "r"}})
        return httpx.Response(200, json={"user_id": "u"})

    def renew() -> bool:
        current["t"] = next(tokens)
        return True

    c = ApiClient("http://api.test", lambda: current["t"], transport=httpx.MockTransport(handler), on_auth_failure=renew)
    assert c.me() == {"user_id": "u"} and seen == ["Bearer old", "Bearer new"]
    with pytest.raises(AuthExpired):
        client(lambda r: httpx.Response(401, json={"error": {"code": "unauthorized", "message": "x",
                                                             "request_id": "r"}})).me()


def test_sse_stream_parsing() -> None:
    text = 'event: progress\ndata: {"step": "a", "label": "A"}\n\nevent: done\ndata: {"request_id": "r", "status": "x"}\n\n'
    assert list(parse_sse(iter(text.splitlines()))) == [("progress", {"step": "a", "label": "A"}),
                                                       ("done", {"request_id": "r", "status": "x"})]

    def handler(request):
        assert request.url.path == "/v1/sessions/s1/messages" and request.headers["authorization"] == "Bearer tok"
        return httpx.Response(200, content=text.encode(), headers={"content-type": "text/event-stream"})

    assert [e for e, _ in client(handler).send("s1", "q")] == ["progress", "done"]


def test_stream_errors_before_the_stream() -> None:
    def handler(request):
        return httpx.Response(429, json={"error": {"code": "rate_limited", "message": "Slow down.", "request_id": "r"}})

    with pytest.raises(ApiError, match="rate_limited"):
        list(client(handler).send("s1", "q"))


def test_download_file_name() -> None:
    def handler(request):
        return httpx.Response(200, content=b"%PDF", headers={"content-type": "application/pdf",
                                                             "content-disposition": 'attachment; filename="r-1.pdf"'})

    got = client(handler).download("f")
    assert (got.content, got.file_name, got.content_type) == (b"%PDF", "r-1.pdf", "application/pdf")
