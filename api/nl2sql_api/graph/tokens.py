"""Token counting for the conversation budget (plan.md §9.4, CM-10).

The count of a history is the sum of the tokens of the running summary and of each message's text, with the
chat model's tiktoken encoding (``o200k_base`` when tiktoken does not know the model). Per-message framing
tokens are not counted; the budget is a ceiling for the history text, not for the whole request.
"""
from __future__ import annotations

from functools import lru_cache
from typing import Iterable

import tiktoken

FALLBACK_ENCODING = "o200k_base"


@lru_cache(maxsize=8)
def _encoding(model: str | None) -> tiktoken.Encoding:
    if model:
        try:
            return tiktoken.encoding_for_model(model)
        except KeyError:
            pass
    return tiktoken.get_encoding(FALLBACK_ENCODING)


class TokenCounter:
    def __init__(self, model: str | None = None) -> None:
        self.encoding = _encoding(model)

    def count(self, text: str | None) -> int:
        return len(self.encoding.encode(text or "", disallowed_special=()))

    def history(self, summary: str | None, texts: Iterable[str]) -> int:
        return self.count(summary) + sum(self.count(t) for t in texts)

    def truncate(self, text: str, max_tokens: int) -> str:
        """The longest prefix of ``text`` within ``max_tokens`` (used to cap a running summary)."""
        tokens = self.encoding.encode(text, disallowed_special=())
        return text if len(tokens) <= max_tokens else self.encoding.decode(tokens[:max_tokens])
