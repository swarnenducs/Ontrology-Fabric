"""The LLM factory: chat models and embeddings for any LangChain provider.

Switching provider is configuration only (``LLM_PROVIDER`` / ``LLM_CHAT_MODEL`` / ``LLM_API_KEY`` and
``EMBED_*``); nothing else in the code base names a provider. Built on LangChain's ``init_chat_model``
and ``init_embeddings`` (langchain 1.5.x, verified 2026-12-03).

* Any provider ``init_chat_model`` supports works, provided its integration package is installed
  (``langchain-openai`` is pinned; e.g. ``pip install langchain-anthropic`` for ``anthropic``).
* ``azure_openai``: ``*_MODEL`` is the deployment name; endpoint and API version come from settings.
  Without an API key it authenticates with Entra ID (``DefaultAzureCredential``, imported lazily).
* API keys are passed explicitly from ``Settings``. When no key is configured, the provider's own
  environment variable applies (e.g. ``ANTHROPIC_API_KEY``).
"""
from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from langchain_core.embeddings import Embeddings
    from langchain_core.language_models import BaseChatModel

    from src.config import Settings

_AZURE_COGNITIVE_SCOPE = "https://cognitiveservices.azure.com/.default"


class LLMConfigError(RuntimeError):
    """The configured provider/model cannot be built (missing model, unknown provider, missing package)."""


def _azure_kwargs(settings: Settings, deployment: str, api_key: str | None) -> dict[str, Any]:
    kwargs: dict[str, Any] = {
        "azure_endpoint": settings.AZURE_OPENAI_ENDPOINT,
        "api_version": settings.AZURE_OPENAI_API_VERSION,
        "azure_deployment": deployment,
    }
    if api_key is None:
        from azure.identity import DefaultAzureCredential, get_bearer_token_provider

        kwargs["azure_ad_token_provider"] = get_bearer_token_provider(DefaultAzureCredential(), _AZURE_COGNITIVE_SCOPE)
    return kwargs


def _build(kind: str, provider: str, factory, model: str, kwargs: dict[str, Any]):
    try:
        return factory(model, provider, kwargs)
    except ImportError as exc:
        raise LLMConfigError(
            f"{kind} provider {provider!r} needs its LangChain integration package "
            f"(e.g. pip install langchain-{provider.split('_')[0]}): {exc}"
        ) from exc
    except ValueError as exc:  # unsupported provider / unknown model id
        raise LLMConfigError(f"cannot build {kind} model {model!r} for provider {provider!r}: {exc}") from exc


def chat_model(settings: Settings, **overrides: Any) -> BaseChatModel:
    """A chat model for ``settings``. ``overrides`` (e.g. ``temperature``) win over settings."""
    from langchain.chat_models import init_chat_model

    if not settings.LLM_CHAT_MODEL:
        raise LLMConfigError("LLM_CHAT_MODEL is not set")
    provider = settings.LLM_PROVIDER
    model = settings.LLM_CHAT_MODEL
    api_key = settings.LLM_API_KEY.get_secret_value() if settings.LLM_API_KEY else None

    kwargs: dict[str, Any] = {"timeout": settings.LLM_TIMEOUT_S, "max_retries": settings.LLM_MAX_RETRIES}
    if settings.LLM_TEMPERATURE is not None:
        kwargs["temperature"] = settings.LLM_TEMPERATURE
    if api_key is not None:
        kwargs["api_key"] = api_key
    if provider == "azure_openai":
        kwargs |= _azure_kwargs(settings, model, api_key)
    kwargs |= overrides

    return _build("chat", provider, lambda m, p, kw: init_chat_model(m, model_provider=p, **kw), model, kwargs)


def embeddings_api_key(settings: Settings) -> str | None:
    if settings.EMBED_API_KEY is not None:
        return settings.EMBED_API_KEY.get_secret_value()
    if settings.EMBED_PROVIDER == settings.LLM_PROVIDER and settings.LLM_API_KEY is not None:
        return settings.LLM_API_KEY.get_secret_value()
    return None


def embeddings(settings: Settings) -> Embeddings:
    """The embedding model for ``settings`` (the same model must index and query Chroma, C12)."""
    from langchain.embeddings import init_embeddings

    provider = settings.EMBED_PROVIDER
    model = settings.EMBED_MODEL
    api_key = embeddings_api_key(settings)

    kwargs: dict[str, Any] = {}
    if api_key is not None:
        kwargs["api_key"] = api_key
    if provider == "azure_openai":
        kwargs |= _azure_kwargs(settings, model, api_key)

    return _build("embedding", provider, lambda m, p, kw: init_embeddings(m, provider=p, **kw), model, kwargs)


def embedding_identity(settings: Settings) -> dict[str, str]:
    """Recorded in the Chroma collection metadata; the retriever refuses to query on a mismatch (C12)."""
    return {"embed_provider": settings.EMBED_PROVIDER, "embed_model": settings.EMBED_MODEL}
