"""Real-provider smoke test: the configured chat and embedding models answer.

Marked ``real_llm``: excluded from the default run (pytest.ini); run with ``pytest -m real_llm``.
Uses your .env (LLM_PROVIDER / LLM_CHAT_MODEL / LLM_API_KEY, EMBED_*). Costs a few tokens.
"""
from __future__ import annotations

import pytest

from src.config import Settings
from src.llm.factory import chat_model, embeddings

pytestmark = [pytest.mark.env_local, pytest.mark.real_llm]


@pytest.fixture
def real_settings() -> Settings:
    s = Settings()  # reads .env on purpose
    if not s.LLM_CHAT_MODEL:
        pytest.skip("LLM_CHAT_MODEL is not configured in .env")
    return s


def test_chat_model_answers(real_settings: Settings) -> None:
    reply = chat_model(real_settings).invoke("Reply with exactly the word OK.")
    assert "OK" in str(reply.content).upper()


def test_embeddings_have_a_stable_dimension(real_settings: Settings) -> None:
    emb = embeddings(real_settings)
    a, b = emb.embed_documents(["contract price", "class of trade"])
    assert len(a) == len(b) > 0
