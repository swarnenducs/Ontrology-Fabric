"""UI settings: environment validation and the single-APP_ENV-reader rule."""
from __future__ import annotations

import ast

import pytest
from pydantic import ValidationError

from nl2sql_ui.config import PROJECT_ROOT, Settings

pytestmark = [pytest.mark.env_local, pytest.mark.gate_pr]

AZURE = {"APP_ENV": "azure", "UI_REQUIRE_AUTH": True, "API_BASE_URL": "https://api.example.internal"}


def test_env_example_loads_as_local() -> None:
    s = Settings(_env_file=PROJECT_ROOT / ".env.example")
    assert s.is_local and s.dev_login and s.API_BASE_URL.startswith("http://127.0.0.1")


def test_azure_example_values() -> None:
    s = Settings(_env_file=None, **AZURE)
    assert not s.is_local and not s.dev_login


@pytest.mark.parametrize("override, message", [
    ({"UI_REQUIRE_AUTH": False}, "UI_REQUIRE_AUTH must be true"),
    ({"API_BASE_URL": "http://api.example.internal"}, "API_BASE_URL must use https"),
])
def test_azure_requires_auth_and_https(override: dict, message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        Settings(_env_file=None, **{**AZURE, **override})


def test_binding_all_interfaces_needs_auth() -> None:
    with pytest.raises(ValidationError, match="UI_HOST may bind all interfaces"):
        Settings(_env_file=None, UI_HOST="0.0.0.0")
    assert Settings(_env_file=None, UI_HOST="0.0.0.0", UI_REQUIRE_AUTH=True).UI_HOST == "0.0.0.0"


def test_api_url_must_be_http() -> None:
    with pytest.raises(ValidationError, match="API_BASE_URL must be an http"):
        Settings(_env_file=None, API_BASE_URL="file:///etc/passwd")


def test_ui_has_no_backend_settings() -> None:
    """The UI only talks to the REST API: no database, LLM, ontology, MCP or admin-key settings."""
    for prefix in ("LLM_", "EMBED_", "FABRIC_", "GOLD_", "CONTEXT_", "JWT_", "ADMIN_", "MCP_", "CHROMA_", "AZURE_"):
        assert not [n for n in Settings.model_fields if n.startswith(prefix)], prefix


def test_no_gradio_share_setting() -> None:
    """SEC-10 groundwork: there is no setting that could enable a public Gradio share link."""
    assert not any("SHARE" in name for name in Settings.model_fields)


def test_app_env_is_read_only_in_config() -> None:
    package = PROJECT_ROOT / "nl2sql_ui"
    offenders = [f"{p.relative_to(PROJECT_ROOT)}:{n.lineno}" for p in package.rglob("*.py") if p != package / "config.py"
                 for n in ast.walk(ast.parse(p.read_text(encoding="utf-8")))
                 if (isinstance(n, ast.Attribute) and n.attr == "APP_ENV")
                 or (isinstance(n, ast.Constant) and n.value == "APP_ENV")]
    assert offenders == []
