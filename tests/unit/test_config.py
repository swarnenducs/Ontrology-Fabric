"""Phase 1 smoke tests: settings, environment validation and the single-APP_ENV-reader rule."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest
from pydantic import ValidationError

from src.config import PROJECT_ROOT, SECRET_SETTING_NAMES, Settings
from tests.conftest import AZURE_EXAMPLE_VALUES

pytestmark = [pytest.mark.env_local, pytest.mark.gate_pr]


def test_env_example_loads_as_local() -> None:
    s = Settings(_env_file=PROJECT_ROOT / ".env.example")
    assert s.APP_ENV == "local"
    assert s.is_local and not s.is_azure
    assert s.QUERY_ROW_CAP == 500
    assert s.admin_keys == ()  # example ships with no admin key


def test_local_fixture(local_settings: Settings) -> None:
    assert local_settings.sql_dialect == "sqlite"
    assert local_settings.procedures_available is False
    assert local_settings.dev_token_route_enabled is True
    assert local_settings.docs_public is True
    assert local_settings.accepted_jwt_algorithms == ("HS256",)
    assert [k.key_id for k in local_settings.admin_keys] == ["current", "rotating"]


def test_azure_example_values(azure_settings: Settings) -> None:
    assert azure_settings.sql_dialect == "tsql"
    assert azure_settings.procedures_available is True
    assert azure_settings.dev_token_route_enabled is False
    assert azure_settings.docs_public is False
    assert azure_settings.accepted_jwt_algorithms == ("RS256",)


@pytest.mark.parametrize(
    "override, message",
    [
        ({"FABRIC_SQL_ENDPOINT": None}, "FABRIC_SQL_ENDPOINT is required"),
        ({"CONTEXT_SQL_SERVER": None}, "CONTEXT_SQL_SERVER is required"),
        ({"ENTRA_TENANT_ID": None}, "ENTRA_TENANT_ID is required"),
        ({"UI_REQUIRE_AUTH": False}, "UI_REQUIRE_AUTH must be true"),
        ({"LLM_PROVIDER": "openai"}, "LLM_PROVIDER must be 'azure_openai'"),
        ({"LLM_PROVIDER": "anthropic"}, "LLM_PROVIDER must be 'azure_openai'"),
        ({"EMBED_PROVIDER": "openai"}, "EMBED_PROVIDER must be 'azure_openai'"),
        ({"LLM_CHAT_MODEL": None}, "LLM_CHAT_MODEL"),
        ({"AZURE_OPENAI_API_VERSION": None}, "AZURE_OPENAI_API_VERSION is required"),
        ({"JWT_DEV_SECRET": "x" * 40}, "JWT_DEV_SECRET must not be set"),
        ({"FABRIC_AUTH": "service_principal"}, "AZURE_CLIENT_SECRET is required"),
    ],
)
def test_azure_requires_its_keys(override: dict, message: str, admin_key_current) -> None:
    values = {**AZURE_EXAMPLE_VALUES, "ADMIN_API_KEY_HASHES": admin_key_current.config_entry, **override}
    with pytest.raises(ValidationError, match=message):
        Settings(_env_file=None, **values)


def test_azure_requires_admin_key_hashes() -> None:
    with pytest.raises(ValidationError, match="ADMIN_API_KEY_HASHES is required"):
        Settings(_env_file=None, **AZURE_EXAMPLE_VALUES)


def test_local_requires_strong_dev_secret() -> None:
    with pytest.raises(ValidationError, match="JWT_DEV_SECRET"):
        Settings(_env_file=None, APP_ENV="local", JWT_DEV_SECRET="short")


def test_admin_key_must_be_a_hash_not_a_plain_key(jwt_dev_secret: str) -> None:
    with pytest.raises(ValidationError, match="SHA-256 hex"):
        Settings(_env_file=None, JWT_DEV_SECRET=jwt_dev_secret, ADMIN_API_KEY_HASHES="ops:my-plain-admin-key")


def test_admin_key_default_id_and_duplicates(jwt_dev_secret: str) -> None:
    digest = "a" * 64
    s = Settings(_env_file=None, JWT_DEV_SECRET=jwt_dev_secret, ADMIN_API_KEY_HASHES=digest)
    assert s.admin_keys[0].key_id == "aaaaaaaa"
    with pytest.raises(ValidationError, match="unique"):
        Settings(_env_file=None, JWT_DEV_SECRET=jwt_dev_secret, ADMIN_API_KEY_HASHES=f"k:{digest},k:{'b' * 64}")


def test_cors_wildcard_rejected(jwt_dev_secret: str) -> None:
    with pytest.raises(ValidationError, match="not allowed"):
        Settings(_env_file=None, JWT_DEV_SECRET=jwt_dev_secret, CORS_ALLOWED_ORIGINS="*")


def test_compaction_threshold_is_fraction_of_budget(jwt_dev_secret: str) -> None:
    # CM-11 setup: budget 2,000 at 75% -> compaction when tokens are strictly above 1,500.
    s = Settings(_env_file=None, JWT_DEV_SECRET=jwt_dev_secret, CONTEXT_MAX_TOKENS=2000, CONTEXT_COMPACT_AT=0.75)
    assert s.compact_at_tokens == 1500


def test_public_view_hides_secret_values(local_settings: Settings, jwt_dev_secret: str, admin_key_current) -> None:
    view = local_settings.public_view()
    rendered = repr(view) + repr(local_settings)
    assert jwt_dev_secret not in rendered
    assert admin_key_current.sha256 not in rendered
    for name in SECRET_SETTING_NAMES:
        assert view[name] in (None, "***set***")


def test_app_env_is_read_only_in_config() -> None:
    """Execution rule 3: no module other than src/config.py mentions APP_ENV."""
    offenders: list[str] = []
    for path in (PROJECT_ROOT / "src").rglob("*.py"):
        if path.name == "config.py" and path.parent.name == "src":
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and node.attr == "APP_ENV":
                offenders.append(f"{path.relative_to(PROJECT_ROOT)}:{node.lineno}")
            if isinstance(node, ast.Constant) and node.value == "APP_ENV":
                offenders.append(f"{path.relative_to(PROJECT_ROOT)}:{node.lineno}")
    assert offenders == [], f"APP_ENV read outside src/config.py: {offenders}"


def test_no_gradio_share_setting() -> None:
    """SEC-10 groundwork: there is no setting that could enable a public Gradio share link."""
    assert not any("SHARE" in name for name in Settings.model_fields)
