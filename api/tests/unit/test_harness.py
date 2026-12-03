"""Phase 1 smoke tests for the test harness itself (stub LLM, token factory, admin keys)."""

from __future__ import annotations

import jwt
import pytest
from pydantic import BaseModel

from tests.support.stub_llm import Fail, StubLLM, StubLLMMalformedOutput, StubLLMRateLimited, StubLLMTimeout
from tests.support.tokens import TokenFactory

pytestmark = [pytest.mark.env_local, pytest.mark.gate_pr]


class _Intent(BaseModel):
    intent: str


def test_stub_llm_scripted_and_structured(stub_llm: StubLLM) -> None:
    stub_llm.script("INTENT_ROUTER_PROMPT", {"intent": "data_query"}, '{"intent": "end_session"}')
    assert stub_llm.invoke("INTENT_ROUTER_PROMPT", {}, _Intent).intent == "data_query"
    assert stub_llm.invoke("INTENT_ROUTER_PROMPT", {}, _Intent).intent == "end_session"
    assert len(stub_llm.calls_for("INTENT_ROUTER_PROMPT")) == 2
    with pytest.raises(AssertionError, match="no scripted response"):
        stub_llm.invoke("INTENT_ROUTER_PROMPT", {})


def test_stub_llm_failure_injection(stub_llm: StubLLM) -> None:
    stub_llm.script("SESSION_SUMMARY_PROMPT", "ok")
    stub_llm.fail_next("SESSION_SUMMARY_PROMPT", Fail.RATE_LIMIT)
    stub_llm.fail_next("SESSION_SUMMARY_PROMPT", Fail.TIMEOUT)
    with pytest.raises(StubLLMTimeout):
        stub_llm.invoke("SESSION_SUMMARY_PROMPT", {})
    with pytest.raises(StubLLMRateLimited):
        stub_llm.invoke("SESSION_SUMMARY_PROMPT", {})
    assert stub_llm.invoke("SESSION_SUMMARY_PROMPT", {}) == "ok"
    stub_llm.script("X", Fail.MALFORMED_JSON, "not json")
    with pytest.raises(StubLLMMalformedOutput):
        stub_llm.invoke("X", {}, _Intent)
    with pytest.raises(StubLLMMalformedOutput):
        stub_llm.invoke("X", {}, _Intent)


async def test_stub_llm_async(stub_llm: StubLLM) -> None:
    stub_llm.script("P", {"intent": "export_pdf"})
    assert (await stub_llm.ainvoke("P", {}, _Intent)).intent == "export_pdf"


def _decode_local(token: str, factory: TokenFactory) -> dict:
    return jwt.decode(token, factory.secret, algorithms=["HS256"], audience=factory.audience, issuer=factory.issuer, leeway=60)


def test_local_token_factory_variants(local_tokens: TokenFactory) -> None:
    claims = _decode_local(local_tokens.valid("user_a"), local_tokens)
    assert claims["sub"] == "user_a"
    assert _decode_local(local_tokens.admin(), local_tokens)["roles"] == ["Admin"]
    assert _decode_local(local_tokens.expired(seconds_ago=30), local_tokens)  # within leeway (JWT-05)
    broken = {
        "expired": local_tokens.expired(seconds_ago=120),
        "nbf": local_tokens.not_yet_valid(),
        "aud": local_tokens.wrong_audience(),
        "iss": local_tokens.wrong_issuer(),
        "sig": local_tokens.bad_signature(),
        "none": local_tokens.alg_none(),
        "malformed": TokenFactory.malformed(),
    }
    for name, token in broken.items():
        with pytest.raises(jwt.PyJWTError):
            _decode_local(token, local_tokens)
        assert name


def test_azure_token_factory(azure_tokens: TokenFactory, entra_jwks: dict) -> None:
    key = jwt.PyJWK(entra_jwks["keys"][0]).key
    token = azure_tokens.valid("oid-123")
    assert jwt.get_unverified_header(token)["kid"] == entra_jwks["keys"][0]["kid"]
    claims = jwt.decode(token, key, algorithms=["RS256"], audience=azure_tokens.audience, issuer=azure_tokens.issuer)
    assert claims["oid"] == "oid-123" and claims["tid"] == azure_tokens.tenant_id
    assert jwt.get_unverified_header(azure_tokens.unknown_kid())["kid"] == "unknown-kid"
    assert jwt.decode(azure_tokens.wrong_tenant(), key, algorithms=["RS256"], audience=azure_tokens.audience)["tid"] != azure_tokens.tenant_id


def test_admin_keys_are_distinct_and_hashed(admin_key_current, admin_key_rotating, local_settings) -> None:
    assert admin_key_current.value != admin_key_rotating.value
    hashes = {k.sha256_hex for k in local_settings.admin_keys}
    assert hashes == {admin_key_current.sha256, admin_key_rotating.sha256}
    assert admin_key_current.value not in repr(local_settings)
