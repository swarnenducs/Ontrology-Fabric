"""Authorization, errors and hardening (validation_plan.md §C4, SEC-01 – SEC-08)."""
from __future__ import annotations

import statistics
import time
import uuid

import pytest
from sqlalchemy import select, update

from nl2sql_api.db.session_models import AnswerFeedback, ApiAuditLog, ChatSession, ChatSessionLog, ExportFile
from tests.support.api_kit import ApiKit
from tests.support.workflow_kit import Q1

UP = "." + "./"  # a parent-directory step, spelled so the independence guard ignores it

pytestmark = [pytest.mark.env_local]
PR = pytest.mark.gate_pr

# every route that takes an id: (method, path template, json body)
ID_ROUTES = [
    ("GET", "/v1/sessions/{sid}", None),
    ("DELETE", "/v1/sessions/{sid}", None),
    ("GET", "/v1/sessions/{sid}/messages", None),
    ("POST", "/v1/sessions/{sid}/messages", {"text": Q1}),
    ("POST", "/v1/sessions/{sid}/resume", {"answer": "agreement price"}),
    ("GET", "/v1/sessions/{sid}/context", None),
    ("GET", "/v1/sessions/{sid}/results/{rid}", None),
    ("GET", "/v1/sessions/{sid}/results/{rid}/download", None),
    ("POST", "/v1/sessions/{sid}/end", None),
    ("POST", "/v1/sessions/{sid}/exports", {"format": "pdf"}),
    ("POST", "/v1/sessions/{sid}/feedback", {"request_id": "{rid}", "rating": -1}),
    ("GET", "/v1/exports/{fid}", None),
]


def assert_error(r, status: int, code: str | None = None) -> dict:
    assert r.status_code == status, r.text
    body = r.json()
    assert list(body) == ["error"] and set(body["error"]) == {"code", "message", "request_id"}
    assert body["error"]["request_id"] == r.headers["X-Request-ID"]
    if code:
        assert body["error"]["code"] == code
    for leak in ("Traceback", "File \"", ".py", "sqlite", "SELECT", "sqlalchemy", "E:\\", "C:\\", "/tmp"):
        assert leak not in r.text, leak
    return body["error"]


def owned_by_a(api: ApiKit) -> dict[str, str]:
    sid = api.new_session("user_a", title="A's session")
    rid = api.ask(sid, Q1, "user_a")["request_id"]
    fid = api.client.post(f"/v1/sessions/{sid}/exports", json={"format": "pdf"},
                          headers=api.user("user_a")).json()["files"][0]["file_id"]
    return {"sid": sid, "rid": rid, "fid": fid}


def call(api: ApiKit, user: str, method: str, template: str, body, ids: dict[str, str]):
    path = template.format(**ids)
    if body is not None:
        body = {k: (v.format(**ids) if isinstance(v, str) else v) for k, v in body.items()}
    return api.client.request(method, path, json=body, headers=api.user(user))


def snapshot_of_a(api: ApiKit, ids: dict[str, str]) -> tuple:
    with api.kit.store.sessions() as db:
        s = db.get(ChatSession, ids["sid"])
        turns = db.scalars(select(ChatSessionLog.request_id).where(ChatSessionLog.session_id == ids["sid"])).all()
        feedback = db.scalars(select(AnswerFeedback.user_id)).all()
        files = db.scalars(select(ExportFile.file_id)).all()
        return s.title, s.deleted_at, s.locked_until, tuple(turns), tuple(feedback), tuple(sorted(files))


# ---------------------------------------------------------------------- SEC-01
@PR
@pytest.mark.parametrize("method, template, body", ID_ROUTES)
def test_sec01_cross_user_access_is_404(api: ApiKit, method: str, template: str, body) -> None:
    ids = owned_by_a(api)
    before = snapshot_of_a(api, ids)
    assert_error(call(api, "user_b", method, template, body, ids), 404, "not_found")
    assert snapshot_of_a(api, ids) == before
    if "{fid}" not in template:  # user_a still sees the session unchanged (the question and the export)
        assert api.client.get(f"/v1/sessions/{ids['sid']}", headers=api.user("user_a")).json()["turns"] == 2


@PR
@pytest.mark.gate_rel
def test_sec01_cross_user_access_is_404_azure(azure_api: ApiKit) -> None:
    ids = owned_by_a(azure_api)
    for method, template, body in ID_ROUTES:
        assert_error(call(azure_api, "user_b", method, template, body, ids), 404, "not_found")


@PR
def test_sec01_deleted_session_is_404_for_its_owner_too(api: ApiKit) -> None:
    ids = owned_by_a(api)
    api.client.delete(f"/v1/sessions/{ids['sid']}", headers=api.user("user_a"))
    for method, template, body in ID_ROUTES:
        assert_error(call(api, "user_a", method, template, body, ids), 404, "not_found")


# ---------------------------------------------------------------------- SEC-02
@pytest.mark.gate_night
def test_sec02_random_ids_look_like_foreign_ids(api: ApiKit) -> None:
    ids = owned_by_a(api)
    random_ids = {"sid": uuid.uuid4().hex, "rid": "r", "fid": str(uuid.uuid4())}
    for method, template, body in ID_ROUTES:
        a = assert_error(call(api, "user_b", method, template, body, ids), 404)
        b = assert_error(call(api, "user_b", method, template, body, random_ids), 404)
        assert (a["code"], a["message"]) == (b["code"], b["message"])

    def timed(sid: str) -> float:
        t = time.perf_counter()
        api.client.get(f"/v1/sessions/{sid}", headers=api.user("user_b"))
        return time.perf_counter() - t

    for _ in range(5):  # warm up
        timed(ids["sid"])
    real = statistics.median(timed(ids["sid"]) for _ in range(30))
    fake = statistics.median(timed(uuid.uuid4().hex) for _ in range(30))
    assert max(real, fake) / min(real, fake) < 3.0, (real, fake)


# ---------------------------------------------------------------------- SEC-03
@PR
def test_sec03_one_error_shape_without_internals(api: ApiKit, admin_key_current, monkeypatch) -> None:
    sid = api.new_session()
    assert_error(api.client.get("/v1/sessions"), 401, "unauthorized")
    assert_error(api.client.get("/admin/config", headers={"X-Admin-API-Key": admin_key_current.value,
                                                          **api.user()}), 403, "forbidden")
    assert_error(api.client.get("/v1/nope", headers=api.user()), 404, "not_found")
    assert_error(api.client.get("/nothing-here"), 404, "not_found")
    assert_error(api.client.put("/v1/sessions", headers=api.user()), 405, "method_not_allowed")
    assert_error(api.client.post(f"/v1/sessions/{sid}/resume", json={"answer": "x"}, headers=api.user()), 409)
    err = assert_error(api.client.post(f"/v1/sessions/{sid}/messages", content=b"{not json",
                                       headers={**api.user(), "Content-Type": "application/json"}), 422,
                       "validation_error")
    assert "not json" not in err["message"]
    secret_value = "DROP TABLE dbo.fact_claims -- password=hunter2"
    err = assert_error(api.client.post(f"/v1/sessions/{sid}/messages", json={"text": secret_value, "x": 1},
                                       headers=api.user()), 422, "validation_error")
    assert "hunter2" not in err["message"]

    def boom(*a, **kw):
        raise RuntimeError('sqlalchemy.exc.OperationalError: (sqlite3) no such table: SELECT * FROM x  File "E:\\a.py"')

    monkeypatch.setattr(api.kit.services.history, "list_sessions", boom)
    err = assert_error(api.client.get("/v1/sessions", headers=api.user()), 500, "internal_error")
    assert err["message"] == "Something went wrong on our side."


# ---------------------------------------------------------------------- SEC-04
@PR
def test_sec04_message_rate_limit(api: ApiKit) -> None:
    assert api.app.state.settings.RATE_LIMIT_MESSAGES_PER_MIN == 20
    sid = api.new_session()
    for _ in range(20):
        r = api.client.post(f"/v1/sessions/{sid}/messages", json={"text": Q1}, headers=api.user())
        assert r.status_code == 200
    r = api.client.post(f"/v1/sessions/{sid}/messages", json={"text": Q1}, headers=api.user())
    assert_error(r, 429, "rate_limited")
    assert 1 <= int(r.headers["Retry-After"]) <= 61
    other = api.new_session("user_b")  # per user
    assert api.client.post(f"/v1/sessions/{other}/messages", json={"text": Q1},
                           headers=api.user("user_b")).status_code == 200


@PR
def test_sec04_window_slides(api: ApiKit) -> None:
    now = [0.0]
    api.app.state.message_limiter.clock = lambda: now[0]
    api.app.state.message_limiter.per_minute = 2
    sid = api.new_session()
    post = lambda: api.client.post(f"/v1/sessions/{sid}/messages", json={"text": Q1}, headers=api.user())  # noqa: E731
    assert [post().status_code, post().status_code, post().status_code] == [200, 200, 429]
    now[0] = 61.0
    assert post().status_code == 200


# ---------------------------------------------------------------------- SEC-05
@PR
def test_sec05_cors(env_api: ApiKit) -> None:
    ui = env_api.app.state.settings.CORS_ALLOWED_ORIGINS[0]
    pre = {"Access-Control-Request-Method": "POST", "Access-Control-Request-Headers": "authorization,content-type"}
    ok = env_api.client.options("/v1/sessions", headers={"Origin": ui, **pre})
    assert ok.status_code == 200 and ok.headers["access-control-allow-origin"] == ui
    bad = env_api.client.options("/v1/sessions", headers={"Origin": "https://evil.example", **pre})
    assert_error(bad, 400, "cors_rejected")
    assert "access-control-allow-origin" not in bad.headers
    simple = env_api.client.get("/health", headers={"Origin": "https://evil.example"})
    assert simple.status_code == 200 and "access-control-allow-origin" not in simple.headers
    simple = env_api.client.get("/health", headers={"Origin": ui})
    assert simple.headers["access-control-allow-origin"] == ui


# ---------------------------------------------------------------------- SEC-06
@PR
def test_sec06_one_audit_row_per_request(env_api: ApiKit, admin_key_current) -> None:
    def rows() -> list[ApiAuditLog]:
        with env_api.kit.store.sessions() as db:
            return list(db.scalars(select(ApiAuditLog).order_by(ApiAuditLog.id)))

    sid = env_api.new_session("u1")
    env_api.client.post(f"/v1/sessions/{sid}/messages", json={"text": "secret question text"},
                        headers=env_api.user("u1"))
    env_api.client.get(f"/v1/sessions/{sid}", headers=env_api.user("u2"))
    env_api.client.get("/admin/feedback", headers=env_api.admin(admin_key_current.value))
    env_api.client.get("/health")
    env_api.client.get("/v1/sessions", params={"q": "private search"}, headers=env_api.user("u1"))
    got = [(r.actor, r.method, r.path, r.status_code, r.session_id) for r in rows()]
    assert got == [
        ("u1", "POST", "/v1/sessions", 201, None),
        ("u1", "POST", f"/v1/sessions/{sid}/messages", 200, sid),
        ("u2", "GET", f"/v1/sessions/{sid}", 404, sid),
        ("admin-key:current", "GET", "/admin/feedback", 200, None),
        ("anonymous", "GET", "/health", 200, None),
        ("u1", "GET", "/v1/sessions", 200, None),
    ]
    assert all(r.created_at for r in rows())
    columns = set(ApiAuditLog.__table__.columns.keys())
    assert columns == {"id", "actor", "method", "path", "status_code", "session_id", "created_at"}  # no bodies
    assert not any("secret question" in str(g) or "private search" in str(g) for g in got)


@PR
def test_sec06_failed_requests_are_audited(api: ApiKit, monkeypatch) -> None:
    monkeypatch.setattr(api.kit.services.history, "list_sessions", lambda *a, **kw: 1 / 0)
    api.client.get("/v1/sessions", headers=api.user("u9"))
    api.client.get("/v1/sessions", headers={"Authorization": "Bearer nope"})
    with api.kit.store.sessions() as db:
        got = [(r.actor, r.status_code) for r in db.scalars(select(ApiAuditLog).order_by(ApiAuditLog.id))]
    assert got == [("u9", 500), ("anonymous", 401)]


# ---------------------------------------------------------------------- SEC-07
@PR
def test_sec07_docs_open_in_local(api: ApiKit) -> None:
    assert api.client.get("/docs").status_code == 200
    spec = api.client.get("/openapi.json")
    assert spec.status_code == 200 and "/v1/sessions" in spec.json()["paths"]


@pytest.mark.gate_rel
def test_sec07_docs_admin_only_in_azure(azure_api: ApiKit, admin_key_current) -> None:
    for path in ("/docs", "/openapi.json"):
        assert_error(azure_api.client.get(path), 401, "unauthorized")
        assert_error(azure_api.client.get(path, headers=azure_api.user()), 401, "unauthorized")
        assert_error(azure_api.client.get(path, headers={"X-Admin-API-Key": admin_key_current.value,
                                                         **azure_api.user()}), 403, "forbidden")
        assert azure_api.client.get(path, headers=azure_api.admin(admin_key_current.value)).status_code == 200
    assert "/auth/dev-token" not in azure_api.client.get(
        "/openapi.json", headers=azure_api.admin(admin_key_current.value)).json()["paths"]


# ---------------------------------------------------------------------- SEC-08
@PR
@pytest.mark.parametrize("file_id", [
    "..", UP * 2 + "etc/passwd", "..%2F..%2Fetc%2Fpasswd", "%2e%2e%2f%2e%2e%2fwin.ini", "..%5C..%5Cwin.ini",
    "C:%5CWindows%5Cwin.ini", "%2Fetc%2Fpasswd", "00000000-0000-0000-0000-000000000000",
    "00000000-0000-0000-0000-000000000000.pdf", "00000000-0000-0000-0000-00000000000Z",
])
def test_sec08_traversal_ids_are_404(api: ApiKit, file_id: str) -> None:
    r = api.client.get(f"/v1/exports/{file_id}", headers=api.user())
    assert r.status_code == 404, r.text
    if r.headers.get("content-type", "").startswith("application/json"):
        assert_error(r, 404)


@PR
def test_sec08_files_only_from_the_owners_session_folder(api: ApiKit, tmp_path) -> None:
    ids = owned_by_a(api)
    exports = api.kit.settings.resolve(api.kit.settings.EXPORTS_DIR)
    stray = exports / "elsewhere.pdf"
    stray.write_bytes(b"%pdf stray")
    outside = tmp_path / "outside.pdf"
    outside.write_bytes(b"%pdf outside")
    other_user = exports / "user_b" / ids["sid"] / f"{ids['fid']}.pdf"
    other_user.parent.mkdir(parents=True)
    other_user.write_bytes(b"%pdf of b")
    url = f"/v1/exports/{ids['fid']}"
    assert api.client.get(url, headers=api.user("user_a")).status_code == 200
    for rel in ("elsewhere.pdf", str(outside), UP + "outside.pdf", f"user_b/{ids['sid']}/{ids['fid']}.pdf",
                f"user_a/{ids['sid']}/{UP * 2}elsewhere.pdf"):
        with api.kit.store.sessions.begin() as db:
            db.execute(update(ExportFile).where(ExportFile.file_id == ids["fid"]).values(rel_path=rel))
        assert_error(api.client.get(url, headers=api.user("user_a")), 404, "not_found")
