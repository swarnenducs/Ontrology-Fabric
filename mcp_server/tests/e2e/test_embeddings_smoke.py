"""Real-provider smoke test: the configured embedding model answers.

Marked ``real_llm``: excluded from the default run (pytest.ini); run with ``pytest -m real_llm``.
Uses mcp_server/.env (EMBED_PROVIDER / EMBED_MODEL / EMBED_API_KEY). Costs a few tokens.
"""
from __future__ import annotations

import pytest

from fabric_mcp.config import Settings
from fabric_mcp.llm.factory import embeddings, embeddings_api_key

pytestmark = [pytest.mark.env_local, pytest.mark.real_llm]


@pytest.fixture
def real_settings() -> Settings:
    s = Settings()  # reads mcp_server/.env on purpose
    if embeddings_api_key(s) is None and s.EMBED_PROVIDER != "azure_openai":
        pytest.skip("EMBED_API_KEY is not configured in mcp_server/.env")
    return s


def test_embeddings_have_a_stable_dimension(real_settings: Settings) -> None:
    emb = embeddings(real_settings)
    a, b = emb.embed_documents(["contract price", "class of trade"])
    assert len(a) == len(b) > 0
