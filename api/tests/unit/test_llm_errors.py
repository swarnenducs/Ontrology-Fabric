"""Provider failures are recognised by HTTP status, not by searching the message (SUM-21)."""
from __future__ import annotations

import pytest

from nl2sql_api.llm_errors import is_auth_failure, is_rate_limited, retry_after_s

pytestmark = [pytest.mark.env_local, pytest.mark.gate_pr]


class _Response:
    def __init__(self, status_code: int, headers: dict[str, str] | None = None) -> None:
        self.status_code = status_code
        self.headers = headers or {}


class ProviderError(Exception):
    def __init__(self, status_code: int, headers: dict[str, str] | None = None) -> None:
        super().__init__(f"Error code: {status_code}")
        self.status_code = status_code
        self.response = _Response(status_code, headers)


class RateLimitError(Exception):  # named like the OpenAI client's class, without a status
    pass


def test_429_status_is_a_rate_limit() -> None:
    assert is_rate_limited(ProviderError(429))
    assert is_rate_limited(RateLimitError("slow down"))
    assert not is_rate_limited(ProviderError(500))


def test_a_429_inside_the_message_is_not_a_rate_limit() -> None:
    assert not is_rate_limited(ValueError("no rows for agreement 0004291"))
    assert not is_rate_limited(TimeoutError("timed out after 429 ms"))


def test_a_wrapped_rate_limit_is_found_through_the_cause() -> None:
    try:
        try:
            raise ProviderError(429)
        except ProviderError as inner:
            raise RuntimeError("summary failed") from inner
    except RuntimeError as outer:
        assert is_rate_limited(outer)


def test_retry_after_from_headers_or_attribute() -> None:
    assert retry_after_s(ProviderError(429, {"retry-after": "30"})) == 30.0
    assert retry_after_s(ProviderError(429, {"retry-after-ms": "1500"})) == 1.5
    assert retry_after_s(ProviderError(429, {"retry-after": "Wed, 21 Oct 2026 07:28:00 GMT"})) is None
    assert retry_after_s(ProviderError(429, {"retry-after": "999999"})) == 6 * 3600.0  # capped
    err = RateLimitError("x")
    err.retry_after_s = 12  # type: ignore[attr-defined]
    assert retry_after_s(err) == 12.0
    assert retry_after_s(ValueError("x")) is None


def test_auth_failure_by_status() -> None:
    assert is_auth_failure(ProviderError(401)) and is_auth_failure(ProviderError(403))
    assert not is_auth_failure(ValueError("401 rows found"))
