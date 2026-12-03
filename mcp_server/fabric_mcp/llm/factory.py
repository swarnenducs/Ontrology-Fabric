"""The embedding factory for any LangChain provider (the MCP server owns retrieval and the Chroma index).

Switching provider is configuration only (``EMBED_PROVIDER`` / ``EMBED_MODEL`` / ``EMBED_API_KEY``).
Built on LangChain's ``init_embeddings`` (langchain 1.5.x, verified 2026-12-03).

* ``azure_openai``: ``EMBED_MODEL`` is the deployment name; endpoint and API version come from settings.
  Without an API key it authenticates with Entra ID (``DefaultAzureCredential``, imported lazily).
* The key comes only from ``EMBED_API_KEY``; when it is empty the provider's own environment variable
  (e.g. ``OPENAI_API_KEY``) or Entra ID applies.
"""
from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from langchain_core.embeddings import Embeddings

    from fabric_mcp.config import Settings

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


def embeddings_api_key(settings: Settings) -> str | None:
    return settings.EMBED_API_KEY.get_secret_value() if settings.EMBED_API_KEY is not None else None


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
