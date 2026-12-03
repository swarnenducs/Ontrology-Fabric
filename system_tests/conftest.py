"""System tests: the projects working together. Not part of any project, never shipped.

The three projects (mcp_server/, api/, ui/) share no code. These tests are the only place that loads two of
them in one process (pytest.ini puts both on the path), to check the whole chain and the contract fixtures.
Once the MCP server has a network transport (Phase 8), they call it over MCP instead of importing it.

Run from this folder:  ../.venv/Scripts/python -m pytest            (contract checks)
                       ../.venv/Scripts/python -m pytest -m real_llm (real model, costs tokens)
"""
from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

from fabric_mcp.config import Settings as McpSettings
from fabric_mcp.ontology.loader import Ontology, get_ontology

REPO = Path(__file__).resolve().parent.parent
MCP_ROOT = REPO / "mcp_server"
API_ROOT = REPO / "api"


@pytest.fixture(scope="session")
def ontology() -> Ontology:
    return get_ontology()


@pytest.fixture(scope="session")
def gold_today(tmp_path_factory: pytest.TempPathFactory, ontology: Ontology) -> Path:
    """A mirror seeded with as_of = today, so GETDATE()-relative questions line up."""
    from scripts.seed_gold_mirror import seed  # mcp_server/scripts

    out = tmp_path_factory.mktemp("gold_today") / "gold_dbo.sqlite"
    seed(out, date.today(), ontology)
    return out


@pytest.fixture
def sql_settings(gold_today: Path) -> McpSettings:
    return McpSettings(_env_file=None, APP_ENV="local", GOLD_DB_PATH=gold_today, QUERY_ROW_CAP=500, QUERY_TIMEOUT_S=10)
