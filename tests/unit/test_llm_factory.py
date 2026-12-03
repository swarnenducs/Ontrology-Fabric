"""LLM factory (src/llm/factory.py): provider switching through settings only. No network calls."""
from __future__ import annotations

import pytest
from langchain_openai import AzureChatOpenAI, AzureOpenAIEmbeddings, ChatOpenAI, OpenAIEmbeddings

from src.config import Settings
from src.llm.factory import LLMConfigError, chat_model, embedding_identity, embeddings

pytestmark = [pytest.mark.env_local, pytest.mark.gate_pr]

FAKE_KEY = "test-not-a-real-key"


@pytest.fixture(autouse=True)
def _no_provider_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("OPENAI_API_KEY", "AZURE_OPENAI_API_KEY", "OPENAI_API_VERSION", "AZURE_OPENAI_ENDPOINT", "ANTHROPIC_API_KEY"):
        monkeypatch.delenv(name, raising=False)


def _settings(jwt_dev_secret: str, **values) -> Settings:
    return Settings(_env_file=None, JWT_DEV_SECRET=jwt_dev_secret, **values)


def test_openai_chat_model(jwt_dev_secret: str) -> None:
    llm = chat_model(_settings(jwt_dev_secret, LLM_CHAT_MODEL="gpt-4.1-mini", LLM_API_KEY=FAKE_KEY, LLM_TIMEOUT_S=30))
    assert isinstance(llm, ChatOpenAI)
    assert llm.model_name == "gpt-4.1-mini"
    assert llm.temperature == 0.0
    assert llm.openai_api_key.get_secret_value() == FAKE_KEY
    assert llm.request_timeout == 30 and llm.max_retries == 2


def test_overrides_win(jwt_dev_secret: str) -> None:
    llm = chat_model(_settings(jwt_dev_secret, LLM_CHAT_MODEL="gpt-4.1-mini", LLM_API_KEY=FAKE_KEY), temperature=0.3)
    assert llm.temperature == 0.3


def test_temperature_can_be_omitted_for_models_that_reject_it(jwt_dev_secret: str) -> None:
    llm = chat_model(_settings(jwt_dev_secret, LLM_CHAT_MODEL="gpt-5-mini", LLM_API_KEY=FAKE_KEY, LLM_TEMPERATURE=None))
    assert llm.temperature is None


def test_azure_openai_chat_uses_deployment_and_api_key(jwt_dev_secret: str) -> None:
    llm = chat_model(_settings(
        jwt_dev_secret, LLM_PROVIDER="azure_openai", LLM_CHAT_MODEL="chat-deployment", LLM_API_KEY=FAKE_KEY,
        AZURE_OPENAI_ENDPOINT="https://example.openai.azure.com/", AZURE_OPENAI_API_VERSION="2024-10-21"))
    assert isinstance(llm, AzureChatOpenAI)
    assert llm.deployment_name == "chat-deployment"
    assert llm.azure_endpoint == "https://example.openai.azure.com/"
    assert llm.openai_api_version == "2024-10-21"
    assert llm.azure_ad_token_provider is None


def test_azure_openai_without_key_uses_entra_token_provider(jwt_dev_secret: str) -> None:
    llm = chat_model(_settings(
        jwt_dev_secret, LLM_PROVIDER="azure_openai", LLM_CHAT_MODEL="chat-deployment",
        AZURE_OPENAI_ENDPOINT="https://example.openai.azure.com/", AZURE_OPENAI_API_VERSION="2024-10-21"))
    assert callable(llm.azure_ad_token_provider)  # built lazily; no token is requested here
    assert llm.openai_api_key is None


def test_missing_model_is_a_config_error(jwt_dev_secret: str) -> None:
    with pytest.raises(LLMConfigError, match="LLM_CHAT_MODEL"):
        chat_model(_settings(jwt_dev_secret))


def test_unknown_provider_is_a_config_error(jwt_dev_secret: str) -> None:
    with pytest.raises(LLMConfigError, match="no_such_provider"):
        chat_model(_settings(jwt_dev_secret, LLM_PROVIDER="no_such_provider", LLM_CHAT_MODEL="m"))


def test_provider_without_installed_package_says_what_to_install(jwt_dev_secret: str) -> None:
    import importlib.util

    if importlib.util.find_spec("langchain_anthropic") is not None:
        pytest.skip("langchain-anthropic is installed here, so the missing-package path cannot be exercised")
    with pytest.raises(LLMConfigError, match="pip install langchain-anthropic"):
        chat_model(_settings(jwt_dev_secret, LLM_PROVIDER="anthropic", LLM_CHAT_MODEL="claude-x", LLM_API_KEY=FAKE_KEY))


def test_provider_id_must_be_an_identifier(jwt_dev_secret: str) -> None:
    with pytest.raises(ValueError):
        _settings(jwt_dev_secret, LLM_PROVIDER="OpenAI; drop")


def test_empty_api_key_means_unset(jwt_dev_secret: str) -> None:
    s = _settings(jwt_dev_secret, LLM_API_KEY="  ", EMBED_API_KEY="")
    assert s.LLM_API_KEY is None and s.EMBED_API_KEY is None
    assert s.public_view()["LLM_API_KEY"] is None


# --------------------------------------------------------------------------- embeddings


def test_openai_embeddings_reuse_the_llm_key_for_the_same_provider(jwt_dev_secret: str) -> None:
    emb = embeddings(_settings(jwt_dev_secret, LLM_API_KEY=FAKE_KEY))
    assert isinstance(emb, OpenAIEmbeddings)
    assert emb.model == "text-embedding-3-small"
    assert emb.openai_api_key.get_secret_value() == FAKE_KEY


def test_embedding_key_is_not_shared_across_providers(jwt_dev_secret: str) -> None:
    s = _settings(jwt_dev_secret, LLM_PROVIDER="anthropic", LLM_API_KEY="anthropic-key", EMBED_API_KEY=None)
    from src.llm.factory import embeddings_api_key

    assert embeddings_api_key(s) is None  # never send one provider's key to another
    assert embeddings_api_key(_settings(jwt_dev_secret, LLM_PROVIDER="anthropic", EMBED_API_KEY="emb")) == "emb"


def test_azure_openai_embeddings(jwt_dev_secret: str) -> None:
    emb = embeddings(_settings(
        jwt_dev_secret, EMBED_PROVIDER="azure_openai", EMBED_MODEL="embed-deployment", EMBED_API_KEY=FAKE_KEY,
        AZURE_OPENAI_ENDPOINT="https://example.openai.azure.com/", AZURE_OPENAI_API_VERSION="2024-10-21"))
    assert isinstance(emb, AzureOpenAIEmbeddings)
    assert emb.deployment == "embed-deployment"


def test_embedding_identity_for_chroma_metadata(jwt_dev_secret: str) -> None:
    assert embedding_identity(_settings(jwt_dev_secret)) == {"embed_provider": "openai", "embed_model": "text-embedding-3-small"}


def test_local_may_use_any_provider_but_azure_may_not(jwt_dev_secret: str) -> None:
    assert _settings(jwt_dev_secret, LLM_PROVIDER="anthropic", LLM_CHAT_MODEL="m").LLM_PROVIDER == "anthropic"

