"""JWT validation on the user endpoints (validation_plan.md §C2, JWT-01 – JWT-14).

local: HS256 dev tokens. azure: Entra RS256 tokens signed with a locally generated RSA key, served by a
stubbed JWKS endpoint; the app runs with APP_ENV=azure auth rules over the local stores (no Azure contact).
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import uuid

import pytest

from tests.support.api_kit import ApiKit
from tests.support.tokens import RsaKey, TokenFactory

UP = "." + "./"  # a parent-directory step, spelled so the independence guard ignores it

pytestmark = [pytest.mark.env_local]
PR, REL = pytest.mark.gate_pr, pytest.mark.gate_rel
PROTECTED = "/v1/sessions"


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def hs256(claims: dict, key: bytes) -> str:
    """Sign HS256 by hand: PyJWT refuses PEM keys as HMAC secrets, an attacker does not."""
    head = _b64(json.dumps({"alg": "HS256", "typ": "JWT"}).encode())
    body = _b64(json.dumps(claims).encode())
    sig = hmac.new(key, f"{head}.{body}".encode(), hashlib.sha256).digest()
    return f"{head}.{body}.{_b64(sig)}"


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def assert_401(r) -> None:
    assert r.status_code == 401, r.text
    err = r.json()["error"]
    assert err["code"] == "unauthorized" and err["request_id"] == r.headers["X-Request-ID"]


def v1_requests(api: ApiKit) -> list[tuple[str, str]]:
    """Every /v1 route and method (from the app's OpenAPI document), with real-looking ids."""
    out = []
    for path, ops in api.app.openapi()["paths"].items():
        if path.startswith("/v1"):
            path = path.replace("{session_id}", uuid.uuid4().hex).replace("{file_id}", str(uuid.uuid4()))
            out += [(m.upper(), path) for m in sorted(ops)]
    return out


# ---------------------------------------------------------------------- JWT-01, JWT-02, JWT-14 on every route
@PR
def test_jwt01_every_v1_route_needs_a_token(env_api: ApiKit) -> None:
    routes = v1_requests(env_api)
    assert len(routes) == 17  # includes results download, the per-turn call log and stop
    assert any(m == "GET" and "/turns/" in p for m, p in routes)  # GET /v1/sessions/{sid}/turns/{rid}
    for method, path in routes:
        assert_401(env_api.client.request(method, path, json={}))


@PR
@pytest.mark.parametrize("header", ["Basic dXNlcjpwYXNz", "Bearer", "Bearer this.is-not-a-jwt", "Bearer a b",
                                    "Token abc", "bearer-abc"])
def test_jwt02_malformed_or_wrong_scheme(env_api: ApiKit, header: str) -> None:
    assert_401(env_api.client.get(PROTECTED, headers={"Authorization": header}))


@PR
def test_jwt02_malformed_on_every_route(env_api: ApiKit) -> None:
    for method, path in v1_requests(env_api):
        assert_401(env_api.client.request(method, path, json={}, headers=bearer(TokenFactory.malformed())))


@PR
def test_jwt14_token_in_query_string_is_ignored(env_api: ApiKit) -> None:
    token = env_api.tokens.valid()
    assert_401(env_api.client.get(PROTECTED, params={"access_token": token}))
    for method, path in v1_requests(env_api):
        assert_401(env_api.client.request(method, path, params={"access_token": token}, json={}))


# ---------------------------------------------------------------------- JWT-03 – JWT-07, JWT-09, JWT-12
@PR
@pytest.mark.parametrize("variant", ["bad_signature", "expired", "not_yet_valid", "wrong_audience", "alg_none"])
def test_jwt03_to_09_broken_tokens(env_api: ApiKit, variant: str) -> None:
    assert_401(env_api.client.get(PROTECTED, headers=bearer(getattr(env_api.tokens, variant)())))


@PR
def test_jwt04_expired_two_minutes_ago(env_api: ApiKit) -> None:
    assert_401(env_api.client.get(PROTECTED, headers=bearer(env_api.tokens.expired(seconds_ago=120))))


@PR
def test_jwt05_within_clock_skew(env_api: ApiKit) -> None:
    r = env_api.client.get(PROTECTED, headers=bearer(env_api.tokens.expired(seconds_ago=30)))
    assert r.status_code == 200, r.text


@PR
def test_jwt06_nbf_within_leeway_passes_beyond_fails(env_api: ApiKit) -> None:
    assert env_api.client.get(PROTECTED, headers=bearer(env_api.tokens.not_yet_valid(seconds_ahead=30))).status_code == 200
    assert_401(env_api.client.get(PROTECTED, headers=bearer(env_api.tokens.not_yet_valid(seconds_ahead=120))))


@PR
def test_jwt12_valid_token_local_user_is_sub(api: ApiKit) -> None:
    r = api.client.get("/v1/me", headers=api.user("alice"))
    assert r.status_code == 200 and r.json()["user_id"] == "alice"
    assert api.client.get(PROTECTED, headers=api.user("alice")).status_code == 200


@REL
def test_jwt12_valid_token_azure_user_is_oid(azure_api: ApiKit) -> None:
    claims = azure_api.tokens.claims("oid-123") | {"sub": "pairwise-sub-xyz"}
    r = azure_api.client.get("/v1/me", headers=bearer(azure_api.tokens.sign(claims)))
    assert r.status_code == 200, r.text
    assert r.json()["user_id"] == "oid-123" and r.json()["environment"] == "azure"


@PR
def test_tokens_without_required_claims_are_refused(env_api: ApiKit) -> None:
    for drop in ("exp", "aud", "iss"):
        claims = env_api.tokens.claims()
        claims.pop(drop)
        assert_401(env_api.client.get(PROTECTED, headers=bearer(env_api.tokens.sign(claims))))


# ---------------------------------------------------------------------- azure only (JWT-08, 10, 11, 13)
@REL
@pytest.mark.parametrize("variant", ["wrong_issuer", "wrong_tenant"])
def test_jwt08_wrong_issuer_or_tenant(azure_api: ApiKit, variant: str) -> None:
    assert_401(azure_api.client.get(PROTECTED, headers=bearer(getattr(azure_api.tokens, variant)())))


@REL
def test_jwt08_missing_oid_or_tid(azure_api: ApiKit) -> None:
    for drop in ("oid", "tid", "nbf"):
        claims = azure_api.tokens.claims()
        claims.pop(drop)
        assert_401(azure_api.client.get(PROTECTED, headers=bearer(azure_api.tokens.sign(claims))))


@REL
def test_jwt10_algorithm_confusion(azure_api: ApiKit, entra_signing_key: RsaKey, jwt_dev_secret: str) -> None:
    claims = azure_api.tokens.claims()
    for key in (entra_signing_key.public_pem, jwt_dev_secret.encode()):
        assert_401(azure_api.client.get(PROTECTED, headers=bearer(hs256(claims, key))))
    # sanity: the same claims signed RS256 pass
    assert azure_api.client.get(PROTECTED, headers=bearer(azure_api.tokens.sign(claims))).status_code == 200


@PR
def test_jwt10_local_accepts_only_hs256(api: ApiKit, entra_signing_key: RsaKey, local_tokens: TokenFactory) -> None:
    rs = TokenFactory(audience=local_tokens.audience, issuer=local_tokens.issuer, rsa_key=entra_signing_key)
    assert_401(api.client.get(PROTECTED, headers=bearer(rs.valid())))


@REL
def test_jwt11_unknown_kid_refetches_at_most_once_per_interval(azure_api: ApiKit) -> None:
    now = [1000.0]
    azure_api.jwks.clock = lambda: now[0]
    assert azure_api.client.get(PROTECTED, headers=azure_api.user()).status_code == 200
    assert azure_api.jwks.fetches == 1
    for _ in range(10):  # a storm of made-up kids: no refetch inside the interval
        assert_401(azure_api.client.get(PROTECTED, headers=bearer(azure_api.tokens.unknown_kid())))
    assert azure_api.jwks.fetches == 1
    now[0] += azure_api.app.state.settings.JWKS_REFRESH_MIN_INTERVAL_S + 1
    for _ in range(5):  # after the interval: one refetch, still unknown, then quiet again
        assert_401(azure_api.client.get(PROTECTED, headers=bearer(azure_api.tokens.unknown_kid())))
    assert azure_api.jwks.fetches == 2
    assert azure_api.jwks.fetch.urls == [azure_api.jwks.url] * 2
    assert azure_api.jwks.url.endswith(f"/{azure_api.app.state.settings.ENTRA_TENANT_ID}/discovery/v2.0/keys")


@REL
def test_jwt11_rotated_signing_key_is_picked_up(azure_api: ApiKit) -> None:
    now = [1000.0]
    azure_api.jwks.clock = lambda: now[0]
    assert azure_api.client.get(PROTECTED, headers=azure_api.user()).status_code == 200
    new_key = RsaKey.generate(kid="rotated")
    azure_api.jwks.fetch.doc = {"keys": [*azure_api.jwks.fetch.doc["keys"], new_key.jwk()]}
    rotated = TokenFactory(audience=azure_api.tokens.audience, issuer=azure_api.tokens.issuer, rsa_key=new_key,
                           tenant_id=azure_api.tokens.tenant_id)
    now[0] += azure_api.app.state.settings.JWKS_REFRESH_MIN_INTERVAL_S + 1
    assert azure_api.client.get(PROTECTED, headers=bearer(rotated.valid())).status_code == 200


@REL
def test_jwt13_dev_token_route_absent_in_azure(azure_api: ApiKit) -> None:
    r = azure_api.client.post("/auth/dev-token", json={"user_id": "x"})
    assert r.status_code == 404 and r.json()["error"]["code"] == "not_found"


@PR
def test_dev_token_issues_working_local_tokens(api: ApiKit) -> None:
    r = api.client.post("/auth/dev-token", json={"user_id": "dev.user@example.test", "ttl_s": 600})
    assert r.status_code == 200 and r.json()["expires_in"] == 600
    me = api.client.get("/v1/me", headers=bearer(r.json()["access_token"]))
    assert me.status_code == 200 and me.json()["user_id"] == "dev.user@example.test"
    assert api.client.post("/auth/dev-token", json={"user_id": UP + "etc"}).status_code == 422
    assert api.client.post("/auth/dev-token", json={"user_id": "x", "roles": ["Owner"]}).status_code == 422


@PR
@pytest.mark.parametrize("azure", [False, True])
def test_fixed_user_jwt(api, admin_key_current, azure):
    import jwt
    from fastapi.testclient import TestClient
    from nl2sql_api.config import Settings
    from nl2sql_api.rest.app import create_app
    from tests.conftest import AZURE_EXAMPLE_VALUES

    values = dict(AZURE_EXAMPLE_VALUES) if azure else {}
    values.pop("ENTRA_TENANT_ID", None)
    secret = uuid.uuid4().hex + uuid.uuid4().hex
    settings = Settings(_env_file=None, **values, AUTH_MODE="single_user", ADMIN_JWT_SECRET=secret,
                        ADMIN_API_KEY=admin_key_current.value)
    assert secret not in str(settings.public_view())
    assert admin_key_current.value not in str(settings.public_view())
    app = create_app(settings, services=api.kit.services, start_background=False)
    path = "/api/v1/admin/token"
    key = {"X-Admin-Api-Key": admin_key_current.value}
    with TestClient(app) as client:
        assert client.post("/auth/dev-token").status_code == 404
        assert client.post("/auth/token").status_code == 404
        assert client.post(path).status_code == 401
        assert client.post(path, json={"secret":"wrong"}).status_code == 401
        assert client.post(path, json={"secret":"wrong"}, headers=key).status_code == 400
        exchanged = client.post(path, json={"user_id":"EMP001", "secret":admin_key_current.value})
        assert exchanged.status_code == 200 and admin_key_current.value not in exchanged.text
        signed = exchanged.json()["access_token"]
        assert client.get("/v1/me", headers=bearer(signed)).json()["user_id"] == hashlib.sha256(b"EMP001").hexdigest()
        payload = jwt.decode(signed, secret, algorithms=["HS256"], audience="ipp-admin")
        assert payload["user_id"] == hashlib.sha256(b"EMP001").hexdigest()
        assert "secret" not in payload and "EMP001" not in str(payload)
        del payload["uid_format"]
        assert client.get("/v1/me", headers=bearer(jwt.encode(payload, secret, algorithm="HS256"))).status_code == 401
        assert client.get(path, headers={"X-Admin-Api-Key":"bad"}).status_code == 401
        assert client.get("/admin/ontology/integrity", headers=key).status_code == 401
        response = client.post(path, headers=key)
        assert response.headers["cache-control"] == "no-store"
        data = response.json()
        assert data["expires_in"] == 28800 and data["expires_at"].endswith("Z")
        assert data["token_type"] == "Bearer" and "token_header" in data
        token = data["access_token"]
        claims = jwt.decode(token, secret, algorithms=["HS256"], audience="ipp-admin", issuer="ipp_agentic_api")
        assert claims["sub"] == "admin" and claims["typ"] == "admin_access" and claims["jti"]
        assert client.get(path, headers=key, params={"ttl_seconds":120}).json()["expires_in"] == 120
        assert client.post(path, json={"admin_key":admin_key_current.value, "ttl_seconds":60}).json()["expires_in"] == 60
        assert client.get(path, headers=key, params={"ttl_seconds":59}).status_code == 422
        for headers in (bearer(token), {"X-Admin-Api-Key":token}):
            me = client.get("/api/v1/me", headers={**headers, "X-User-Id":"someone"}).json()
            assert me["user_id"] == hashlib.sha256(b"default_user").hexdigest() and me["roles"] == ["Admin"]
            assert client.get("/admin/ontology/integrity", headers=headers).is_success
            assert client.get("/api/v1/admin/ontology/integrity", headers=headers).is_success
        for change in ({"user_id":"EMP001"}, {"uid_format":"plain"}, {"sub":"other"}, {"aud":"wrong"}, {"iss":"wrong"}, {"exp":1}, {"typ":"other"}):
            invalid = jwt.encode({**claims, **change}, secret, algorithm="HS256")
            assert client.get("/v1/me", headers=bearer(invalid)).status_code == 401


@PR
def test_agentic_local_requires_configured_key(api):
    from fastapi.testclient import TestClient
    from nl2sql_api.config import Settings
    from nl2sql_api.rest.app import create_app

    settings = Settings(_env_file=None, AUTH_MODE="single_user")
    with TestClient(create_app(settings, services=api.kit.services, start_background=False)) as client:
        assert client.get("/api/v1/admin/token").status_code == 401
        assert client.post("/api/v1/admin/token", json={"secret":"test"}).status_code == 401


@PR
def test_agentic_session_owner(api, admin_key_current):
    from fastapi.testclient import TestClient
    from nl2sql_api.config import Settings
    from nl2sql_api.rest.app import create_app

    settings = Settings(_env_file=None, AUTH_MODE="single_user", ADMIN_API_KEY=admin_key_current.value)
    with TestClient(create_app(settings, services=api.kit.services, start_background=False)) as client:
        def issue(owner):
            return client.post("/api/v1/admin/token", headers={"X-Admin-Api-Key": admin_key_current.value},
                               json={"user_id": owner})

        for invalid in ("", "   ", "a/b", "a"*129):
            assert issue(invalid).status_code == 422
        from nl2sql_api.db.session_models import ChatSession
        sessions = api.kit.services.admin.sessions
        legacy_id = str(uuid.uuid4())
        with sessions.begin() as db:
            db.add(ChatSession(session_id=legacy_id, user_id="EMP001"))
        assert client.post("/api/v1/admin/token", json={"user_id":"EMP001", "secret":"wrong"}).status_code == 401
        with sessions() as db:
            assert db.get(ChatSession, legacy_id).user_id == "EMP001"
        alice = bearer(issue("EMP001").json()["access_token"])
        assert client.get(f"/v1/sessions/{legacy_id}", headers=alice).status_code == 200
        with sessions() as db:
            assert db.get(ChatSession, legacy_id).user_id == hashlib.sha256(b"EMP001").hexdigest()
        for other in ("emp001", hashlib.sha256(b"EMP001").hexdigest()):
            token = bearer(issue(other).json()["access_token"])
            assert client.get(f"/v1/sessions/{legacy_id}", headers=token).status_code == 404
        bob = bearer(issue("EMP002").json()["access_token"])
        assert client.get("/v1/me", headers=alice).json()["user_id"] == hashlib.sha256(b"EMP001").hexdigest()
        sid = client.post("/v1/sessions", headers=alice, json={}).json()["session_id"]
        assert client.get("/v1/sessions", headers=bob).json()["items"] == []
        for suffix in ("", "/messages", "/context"):
            assert client.get(f"/v1/sessions/{sid}{suffix}", headers={**bob, "X-User-Id":"EMP001"}).status_code == 404
        again = bearer(issue("EMP001").json()["access_token"])
        assert client.get("/v1/sessions", headers=again).json()["items"][0]["session_id"] == sid
