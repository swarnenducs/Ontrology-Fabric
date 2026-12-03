"""Shared fixtures for the MCP server (validation_plan.md §1).

Every test builds its own ``Settings``: the developer's ``.env`` and process environment
are never read, so results do not depend on the machine.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from fabric_mcp.config import Settings

TEST_TENANT_ID = "11111111-2222-3333-4444-555555555555"


@pytest.fixture(autouse=True)
def _isolate_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """Remove every setting name from the process env so only explicit values apply."""
    for name in Settings.model_fields:
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def local_settings(tmp_path: Path) -> Settings:
    """APP_ENV=local with fresh output folders per test."""
    return Settings(_env_file=None, APP_ENV="local", CHROMA_PATH=tmp_path / "chroma")


AZURE_EXAMPLE_VALUES: dict[str, object] = {
    "APP_ENV": "azure",
    "EMBED_PROVIDER": "azure_openai",
    "EMBED_MODEL": "embed-deployment",
    "AZURE_OPENAI_ENDPOINT": "https://example-resource.openai.azure.com/",
    "AZURE_OPENAI_API_VERSION": "2024-10-21",
    "FABRIC_SQL_ENDPOINT": "example.datawarehouse.fabric.microsoft.com",
    "FABRIC_DATABASE": "gold",
    "FABRIC_AUTH": "interactive",
    "AZURE_TENANT_ID": TEST_TENANT_ID,
    "MCP_HOST": "0.0.0.0",
    "MCP_AUTH_TENANT_ID": TEST_TENANT_ID,
    "MCP_AUTH_AUDIENCE": "api://fabric-gold-mcp-test",
    "MCP_ALLOWED_CLIENT_IDS": "api-client-id",
}


@pytest.fixture
def azure_settings(tmp_path: Path) -> Settings:
    """APP_ENV=azure with example values. Never connects to anything."""
    return Settings(_env_file=None, **AZURE_EXAMPLE_VALUES, CHROMA_PATH=tmp_path / "chroma")
