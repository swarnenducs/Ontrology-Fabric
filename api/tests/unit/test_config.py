"""API settings: environment validation, admin keys, secret hiding and the single-APP_ENV-reader rule."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest
from pydantic import ValidationError

from nl2sql_api.config import PROJECT_ROOT, SECRET_SETTING_NAMES, Settings
from tests.conftest import AZURE_EXAMPLE_VALUES

pytestmark = [pytest.mark.env_local, pytest.mark.gate_pr]


def test_env_example_loads_as_local() -> None:
    s = Settings(_env_file=PROJECT_ROOT / ".env.example")
    assert s.APP_ENV == "local"
    assert s.is_local and not s.is_azure
    assert s.QUERY_ROW_CAP == 500
    assert s.admin_keys == ()  # example ships with no admin key


def test_local_fixture(local_settings: Settings) -> None:
    assert local_settings.dev_token_route_enabled is True
    assert local_settings.docs_public is True
    assert local_settings.accepted_jwt_algorithms == ("HS256",)
    assert [k.key_id for k in local_settings.admin_keys] == ["current", "rotating"]


def test_azure_example_values(azure_settings: Settings) -> None:
    assert azure_settings.dev_token_route_enabled is False
    assert azure_settings.docs_public is False
    assert azure_settings.accepted_jwt_algorithms == ("RS256",)


@pytest.mark.parametrize(
    "override, message",
    [
        ({"CONTEXT_SQL_SERVER": None}, "CONTEXT_SQL_SERVER is required"),
        ({"CONTEXT_SQL_DATABASE": None}, "CONTEXT_SQL_DATABASE is required"),
        ({"ENTRA_TENANT_ID": None}, "ENTRA_TENANT_ID is required"),
        ({"LLM_PROVIDER": "openai"}, "LLM_PROVIDER must be 'azure_openai'"),
        ({"LLM_PROVIDER": "anthropic"}, "LLM_PROVIDER must be 'azure_openai'"),
        ({"LLM_CHAT_MODEL": None}, "LLM_CHAT_MODEL"),
        ({"AZURE_OPENAI_API_VERSION": None}, "AZURE_OPENAI_API_VERSION is required"),
        ({"JWT_DEV_SECRET": "x" * 40}, "JWT_DEV_SECRET must not be set"),
        ({"CONTEXT_SQL_AUTH": "service_principal"}, "AZURE_CLIENT_SECRET is required"),
        ({"MCP_SERVER_URL": "http://mcp.example.internal/mcp"}, "MCP_SERVER_URL must use https"),
        ({"MCP_AUTH_SCOPE": None}, "MCP_AUTH_SCOPE .* is required when APP_ENV=azure"),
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


def test_api_has_no_gold_embedding_or_ui_settings() -> None:
    """The API never holds Gold-data, embedding, ontology or UI settings (no shared config)."""
    for prefix in ("FABRIC_", "GOLD_", "EMBED_", "CHROMA_", "ONTOLOGY_", "OVERLAYS_", "RETRIEVAL_", "UI_"):
        assert not [n for n in Settings.model_fields if n.startswith(prefix)], prefix


def test_mcp_url_must_be_http(jwt_dev_secret: str) -> None:
    with pytest.raises(ValidationError, match="MCP_SERVER_URL must be an http"):
        Settings(_env_file=None, JWT_DEV_SECRET=jwt_dev_secret, MCP_SERVER_URL="file:///etc/passwd")


def test_app_env_is_read_only_in_config() -> None:
    """Execution rule 3: no module other than nl2sql_api/config.py mentions APP_ENV."""
    offenders: list[str] = []
    package = PROJECT_ROOT / "nl2sql_api"
    for path in package.rglob("*.py"):
        if path == package / "config.py":
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and node.attr == "APP_ENV":
                offenders.append(f"{path.relative_to(PROJECT_ROOT)}:{node.lineno}")
            if isinstance(node, ast.Constant) and node.value == "APP_ENV":
                offenders.append(f"{path.relative_to(PROJECT_ROOT)}:{node.lineno}")
    assert offenders == [], f"APP_ENV read outside nl2sql_api/config.py: {offenders}"



def test_ipp_onto_gap_show_reads_the_new_and_the_old_name(jwt_dev_secret: str, monkeypatch) -> None:
    for name in ("IPP_ONTO_GAP_SHOW", "ONTOLOGY_GAP_SHOW"):
        monkeypatch.delenv("IPP_ONTO_GAP_SHOW", raising=False)
        monkeypatch.delenv("ONTOLOGY_GAP_SHOW", raising=False)
        monkeypatch.setenv(name, "false")
        assert Settings(_env_file=None, JWT_DEV_SECRET=jwt_dev_secret).IPP_ONTO_GAP_SHOW is False, name
    monkeypatch.delenv("ONTOLOGY_GAP_SHOW")
    assert Settings(_env_file=None, JWT_DEV_SECRET=jwt_dev_secret).IPP_ONTO_GAP_SHOW is True  # default
