"""The admin API key (validation_plan.md §C3, KEY-01 – KEY-11): key **and** Admin-role JWT on /admin."""
from __future__ import annotations

import ast
import logging
from pathlib import Path

import pytest
from pydantic import ValidationError
from sqlalchemy import select

from nl2sql_api.config import Settings
from nl2sql_api.db.session_models import ApiAuditLog
from nl2sql_api.rest import auth as auth_module
from nl2sql_api.rest.auth import ADMIN_KEY_HEADER, match_admin_key
from tests.api.conftest import rebuilt
from tests.support.api_kit import ApiKit

pytestmark = [pytest.mark.env_local, pytest.mark.gate_pr]
ADMIN = "/admin/config"


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def assert_error(r, status: int, code: str) -> None:
    assert r.status_code == status, r.text
    assert r.json()["error"]["code"] == code and r.json()["error"]["request_id"]


def audit_rows(api: ApiKit) -> list[ApiAuditLog]:
    with api.kit.store.sessions() as db:
        return list(db.scalars(select(ApiAuditLog).order_by(ApiAuditLog.id)))


def test_key01_no_key_with_admin_jwt(env_api: ApiKit) -> None:
    assert_error(env_api.client.get(ADMIN, headers=bearer(env_api.tokens.admin())), 401, "unauthorized")


def test_key02_wrong_key_with_admin_jwt(env_api: ApiKit) -> None:
    assert_error(env_api.client.get(ADMIN, headers=env_api.admin("not-the-key")), 401, "unauthorized")


def test_key03_valid_key_without_jwt(env_api: ApiKit, admin_key_current) -> None:
    assert_error(env_api.client.get(ADMIN, headers={ADMIN_KEY_HEADER: admin_key_current.value}), 401, "unauthorized")
    bad = {ADMIN_KEY_HEADER: admin_key_current.value, **bearer(env_api.tokens.bad_signature())}
    assert_error(env_api.client.get(ADMIN, headers=bad), 401, "unauthorized")


def test_key04_valid_key_with_user_jwt_without_admin_role(env_api: ApiKit, admin_key_current) -> None:
    headers = {ADMIN_KEY_HEADER: admin_key_current.value, **env_api.user()}
    assert_error(env_api.client.get(ADMIN, headers=headers), 403, "forbidden")


def test_key05_valid_key_and_admin_jwt(env_api: ApiKit, admin_key_current) -> None:
    r = env_api.client.get(ADMIN, headers=env_api.admin(admin_key_current.value))
    assert r.status_code == 200, r.text


def test_key06_key_grants_nothing_on_user_routes(env_api: ApiKit, admin_key_current) -> None:
    assert_error(env_api.client.get("/v1/sessions", headers={ADMIN_KEY_HEADER: admin_key_current.value}),
                 401, "unauthorized")
    # with a user token the key is simply ignored: the caller is that user, not an admin
    r = env_api.client.get("/v1/me", headers={ADMIN_KEY_HEADER: admin_key_current.value, **env_api.user("u1")})
    assert r.status_code == 200 and r.json()["user_id"] == "u1" and r.json()["roles"] == []


def test_key06_user_jwt_with_admin_role_alone_never_reaches_admin(env_api: ApiKit) -> None:
    assert_error(env_api.client.get(ADMIN, headers=bearer(env_api.tokens.admin())), 401, "unauthorized")


def test_key07_key_in_query_string(env_api: ApiKit, admin_key_current) -> None:
    r = env_api.client.get(ADMIN, params={"admin_api_key": admin_key_current.value,
                                          ADMIN_KEY_HEADER: admin_key_current.value},
                           headers=bearer(env_api.tokens.admin()))
    assert_error(r, 401, "unauthorized")


def test_key08_rotation(make, admin_key_current, admin_key_rotating) -> None:
    both = make()  # local settings carry both hashes
    for key in (admin_key_current, admin_key_rotating):
        assert both.client.get(ADMIN, headers=both.admin(key.value)).status_code == 200
    rotated = make(ADMIN_API_KEY_HASHES=admin_key_rotating.config_entry)  # the old hash removed
    assert_error(rotated.client.get(ADMIN, headers=rotated.admin(admin_key_current.value)), 401, "unauthorized")
    assert rotated.client.get(ADMIN, headers=rotated.admin(admin_key_rotating.value)).status_code == 200


def test_key08_rotation_azure(make, azure_settings, azure_tokens, entra_jwks, admin_key_current,
                              admin_key_rotating) -> None:
    api = make(azure_settings=azure_settings, azure_tokens=azure_tokens, jwks_doc=entra_jwks,
               ADMIN_API_KEY_HASHES=f"{admin_key_current.config_entry},{admin_key_rotating.config_entry}")
    for key in (admin_key_current, admin_key_rotating):
        assert api.client.get(ADMIN, headers=api.admin(key.value)).status_code == 200


def test_key09_key_never_stored_or_logged(api: ApiKit, admin_key_current, admin_key_rotating, caplog) -> None:
    caplog.set_level(logging.DEBUG)
    key = admin_key_current.value
    api.client.get(ADMIN, headers=api.admin(key))
    api.client.get(ADMIN, headers={ADMIN_KEY_HEADER: key, **api.user()})
    api.client.get(ADMIN, params={"key": key}, headers=bearer(api.tokens.admin()))
    api.client.get("/v1/sessions", headers={ADMIN_KEY_HEADER: key})
    rows = audit_rows(api)
    assert rows and all(key not in f"{r.actor} {r.method} {r.path} {r.session_id}" for r in rows)
    server_side = " | ".join(r.getMessage() for r in caplog.records if not r.name.startswith("httpx"))  # not the client
    assert key not in server_side and admin_key_rotating.value not in server_side
    assert [r.actor for r in rows[:2]] == ["admin-key:current", "admin-key:current"]
    assert rows[2].actor == "anonymous" and rows[2].path == ADMIN  # no query string in the audit
    # config: only hashes are accepted, never a plain key
    with pytest.raises(ValidationError, match="SHA-256"):
        rebuilt(api.kit.settings, ADMIN_API_KEY_HASHES=f"plain:{key}")
    assert key not in str(api.kit.settings.public_view())


def test_key10_constant_time_comparison(monkeypatch, admin_key_current, admin_key_rotating) -> None:
    settings_keys = Settings(_env_file=None, APP_ENV="local", JWT_DEV_SECRET="s" * 32,
                             ADMIN_API_KEY_HASHES=f"{admin_key_current.config_entry},"
                                                  f"{admin_key_rotating.config_entry}").admin_keys
    calls = []
    real = auth_module.hmac.compare_digest
    monkeypatch.setattr(auth_module.hmac, "compare_digest", lambda a, b: calls.append((a, b)) or real(a, b))
    assert match_admin_key(settings_keys, admin_key_current.value).key_id == "current"
    assert len(calls) == 2  # every configured hash is compared, also after a match
    calls.clear()
    assert match_admin_key(settings_keys, "wrong") is None and len(calls) == 2
    # and no plain == on keys anywhere in the module
    tree = ast.parse(Path(auth_module.__file__).read_text("utf-8"))
    fn = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == "match_admin_key")
    assert not any(isinstance(n, ast.Compare) and any(isinstance(o, (ast.Eq, ast.NotEq)) for o in n.ops)
                   for n in ast.walk(fn))


def test_key11_admin_rate_limit(make, admin_key_current) -> None:
    api = make(RATE_LIMIT_ADMIN_PER_MIN=3)
    headers = api.admin(admin_key_current.value)
    assert [api.client.get(ADMIN, headers=headers).status_code for _ in range(3)] == [200] * 3
    r = api.client.get(ADMIN, headers=headers)
    assert_error(r, 429, "rate_limited")
    assert 1 <= int(r.headers["Retry-After"]) <= 61
