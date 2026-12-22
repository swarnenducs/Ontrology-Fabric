"""MCP server settings: environment validation, secret hiding and the single-APP_ENV-reader rule."""

from __future__ import annotations

import ast

import pytest
from pydantic import ValidationError

from fabric_mcp.config import PROJECT_ROOT, SECRET_SETTING_NAMES, Settings
from tests.conftest import AZURE_EXAMPLE_VALUES

pytestmark = [pytest.mark.env_local, pytest.mark.gate_pr]

PACKAGE = PROJECT_ROOT / "fabric_mcp"


def test_env_example_loads_as_local() -> None:
    s = Settings(_env_file=PROJECT_ROOT / ".env.example")
    assert s.APP_ENV == "local" and s.is_local and not s.is_azure
    assert s.QUERY_ROW_CAP == 500


def test_local_fixture(local_settings: Settings) -> None:
    assert local_settings.sql_dialect == "sqlite"
    assert local_settings.procedures_available is False


def test_azure_example_values(azure_settings: Settings) -> None:
    assert azure_settings.sql_dialect == "tsql"
    assert azure_settings.procedures_available is True


@pytest.mark.parametrize(
    "override, message",
    [
        ({"FABRIC_SQL_ENDPOINT": None}, "FABRIC_SQL_ENDPOINT is required"),
        ({"FABRIC_DATABASE": None}, "FABRIC_DATABASE is required"),
        ({"FABRIC_AUTH": None}, "FABRIC_AUTH is required"),
        ({"EMBED_PROVIDER": "openai"}, "EMBED_PROVIDER must be 'azure_openai'"),
        ({"AZURE_OPENAI_API_VERSION": None}, "AZURE_OPENAI_API_VERSION is required"),
        ({"FABRIC_AUTH": "service_principal"}, "AZURE_CLIENT_SECRET is required"),
    ],
)
def test_azure_requires_its_keys(override: dict, message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        Settings(_env_file=None, **{**AZURE_EXAMPLE_VALUES, **override})


def test_mcp_has_no_api_or_ui_settings() -> None:
    """The MCP server never holds chat-model, auth, context-store or UI settings (no shared config)."""
    for prefix in ("LLM_", "JWT_", "ADMIN_", "CONTEXT_", "CHECKPOINT_", "UI_", "CORS_", "RATE_LIMIT_"):
        assert not [n for n in Settings.model_fields if n.startswith(prefix)], prefix


def test_public_view_hides_secret_values() -> None:
    s = Settings(_env_file=None, MCP_UPLOAD_SECRET="z" * 32, EMBED_API_KEY="emb-secret-value", AZURE_CLIENT_SECRET="sp-secret-value")
    view = s.public_view()
    rendered = repr(view) + repr(s)
    assert "emb-secret-value" not in rendered and "sp-secret-value" not in rendered
    for name in SECRET_SETTING_NAMES:
        assert view[name] == "***set***"


def test_env_file_is_the_project_env_whatever_the_cwd() -> None:
    assert Settings.model_config["env_file"] == PROJECT_ROOT / ".env"


def test_app_env_is_read_only_in_config() -> None:
    """Execution rule 3: no module other than fabric_mcp/config.py mentions APP_ENV."""
    offenders: list[str] = []
    for path in PACKAGE.rglob("*.py"):
        if path == PACKAGE / "config.py":
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if (isinstance(node, ast.Attribute) and node.attr == "APP_ENV") or (
                    isinstance(node, ast.Constant) and node.value == "APP_ENV"):
                offenders.append(f"{path.relative_to(PROJECT_ROOT)}:{node.lineno}")
    assert offenders == [], f"APP_ENV read outside fabric_mcp/config.py: {offenders}"
