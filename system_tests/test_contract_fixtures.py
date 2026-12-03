"""The API's copy of the MCP server's ontology fixtures is current (they share no code, so the API tests
read exported files). Refresh: (in mcp_server/) python scripts/export_contract_fixtures.py --out ../api/tests/fixtures/mcp
"""
from __future__ import annotations

import pytest

from conftest import API_ROOT
from fabric_mcp.ontology.loader import Ontology

pytestmark = [pytest.mark.env_local, pytest.mark.gate_pr]


def test_api_fixtures_match_a_fresh_export(ontology: Ontology) -> None:
    from scripts.export_contract_fixtures import render  # mcp_server/scripts

    fixtures = API_ROOT / "tests" / "fixtures" / "mcp"
    for name, text in render(ontology).items():
        assert (fixtures / name).read_text(encoding="utf-8") == text, (
            f"api/tests/fixtures/mcp/{name} is stale: re-run mcp_server/scripts/export_contract_fixtures.py")


UI_ROOT = API_ROOT.parent / "ui"


def test_ui_copy_of_the_api_contract_is_current() -> None:
    """The UI's fake API validates every reply against this copy of api/openapi.json (they share no code).
    Refresh: copy api/openapi.json to ui/tests/fixtures/api/openapi.json."""
    api = (API_ROOT / "openapi.json").read_bytes()
    ui = (UI_ROOT / "tests" / "fixtures" / "api" / "openapi.json").read_bytes()
    assert ui == api, "ui/tests/fixtures/api/openapi.json is stale: copy api/openapi.json there"
