"""Embedding factory (fabric_mcp/llm/factory.py): provider switching through settings only. No network calls."""
from __future__ import annotations

import pytest
from langchain_openai import AzureOpenAIEmbeddings, OpenAIEmbeddings

from fabric_mcp.config import Settings
from fabric_mcp.llm.factory import LLMConfigError, embedding_identity, embeddings, embeddings_api_key

pytestmark = [pytest.mark.env_local, pytest.mark.gate_pr]

FAKE_KEY = "test-not-a-real-key"


@pytest.fixture(autouse=True)
def _no_provider_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("OPENAI_API_KEY", "AZURE_OPENAI_API_KEY", "OPENAI_API_VERSION", "AZURE_OPENAI_ENDPOINT"):
        monkeypatch.delenv(name, raising=False)


def _settings(**values) -> Settings:
    return Settings(_env_file=None, **values)


def test_openai_embeddings_use_the_embedding_key() -> None:
    emb = embeddings(_settings(EMBED_API_KEY=FAKE_KEY))
    assert isinstance(emb, OpenAIEmbeddings)
    assert emb.model == "text-embedding-3-small"
    assert emb.openai_api_key.get_secret_value() == FAKE_KEY


def test_embedding_key_comes_only_from_embed_api_key() -> None:
    assert embeddings_api_key(_settings()) is None  # then the provider's own env var / Entra applies
    assert embeddings_api_key(_settings(EMBED_API_KEY="emb")) == "emb"
    assert "LLM_API_KEY" not in Settings.model_fields  # no chat key to borrow: the MCP server has none


def test_azure_openai_embeddings() -> None:
    emb = embeddings(_settings(
        EMBED_PROVIDER="azure_openai", EMBED_MODEL="embed-deployment", EMBED_API_KEY=FAKE_KEY,
        AZURE_OPENAI_ENDPOINT="https://example.openai.azure.com/", AZURE_OPENAI_API_VERSION="2024-10-21"))
    assert isinstance(emb, AzureOpenAIEmbeddings)
    assert emb.deployment == "embed-deployment"


def test_azure_openai_embeddings_without_key_use_entra() -> None:
    emb = embeddings(_settings(
        EMBED_PROVIDER="azure_openai", EMBED_MODEL="embed-deployment",
        AZURE_OPENAI_ENDPOINT="https://example.openai.azure.com/", AZURE_OPENAI_API_VERSION="2024-10-21"))
    assert callable(emb.azure_ad_token_provider)  # built lazily; no token is requested here


def test_unknown_provider_is_a_config_error() -> None:
    with pytest.raises(LLMConfigError, match="no_such_provider"):
        embeddings(_settings(EMBED_PROVIDER="no_such_provider", EMBED_API_KEY=FAKE_KEY))


def test_provider_id_must_be_an_identifier() -> None:
    with pytest.raises(ValueError):
        _settings(EMBED_PROVIDER="OpenAI; drop")


def test_empty_api_key_means_unset() -> None:
    s = _settings(EMBED_API_KEY="  ")
    assert s.EMBED_API_KEY is None and s.public_view()["EMBED_API_KEY"] is None


def test_embedding_identity_for_chroma_metadata() -> None:
    assert embedding_identity(_settings()) == {"embed_provider": "openai", "embed_model": "text-embedding-3-small"}
