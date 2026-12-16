"""Recognise provider failures by their HTTP status, not by searching error text.

The OpenAI / Azure OpenAI clients raise errors that carry ``status_code`` (and ``response`` with the headers);
wrappers may hide them behind ``__cause__``. Matching "429" in a message was fragile: an agreement number such as
0004291 in an error text looked like a rate limit, and other wording was missed.
"""
from __future__ import annotations

from typing import Any, Iterator

MAX_RETRY_AFTER_S = 6 * 3600.0  # ignore absurd provider hints


def _chain(exc: BaseException | None, depth: int = 6) -> Iterator[BaseException]:
    seen: set[int] = set()
    while exc is not None and depth > 0 and id(exc) not in seen:
        seen.add(id(exc))
        yield exc
        exc = exc.__cause__ or exc.__context__
        depth -= 1


def _status(exc: BaseException) -> int | None:
    for holder in (exc, getattr(exc, "response", None)):
        code = getattr(holder, "status_code", None)
        if isinstance(code, int):
            return code
    return None


def is_rate_limited(exc: BaseException) -> bool:
    """HTTP 429 anywhere in the cause chain, or a client error class named for rate limits."""
    return any(_status(e) == 429 or "ratelimit" in type(e).__name__.lower() for e in _chain(exc))


def is_auth_failure(exc: BaseException) -> bool:
    return any(_status(e) in (401, 403) or "authentication" in type(e).__name__.lower() for e in _chain(exc))


def retry_after_s(exc: BaseException) -> float | None:
    """The provider's "try again in N seconds" hint (``Retry-After`` header or ``retry_after_s``), if any."""
    for e in _chain(exc):
        hint: Any = getattr(e, "retry_after_s", None)
        if hint is None:
            headers = getattr(getattr(e, "response", None), "headers", None) or {}
            try:
                hint = headers.get("retry-after-ms")
                hint = float(hint) / 1000 if hint is not None else headers.get("retry-after")
            except (TypeError, ValueError, AttributeError):
                hint = None
        try:
            value = float(hint) if hint is not None else None
        except (TypeError, ValueError):
            value = None  # an HTTP-date Retry-After: fall back to the configured cool-down
        if value is not None and value >= 0:
            return min(value, MAX_RETRY_AFTER_S)
    return None
