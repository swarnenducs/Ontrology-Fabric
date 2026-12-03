"""Real-provider smoke test: the configured chat model answers.

Marked ``real_llm``: excluded from the default run (pytest.ini); run with ``pytest -m real_llm``.
Uses api/.env (LLM_PROVIDER / LLM_CHAT_MODEL / LLM_API_KEY). Costs a few tokens.
"""
from __future__ import annotations

import pytest

from nl2sql_api.config import Settings
from nl2sql_api.llm.factory import chat_model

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

