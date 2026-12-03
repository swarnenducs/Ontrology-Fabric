"""Identity (plan_ui.md §7): local dev tokens renewed before expiry; azure Easy Auth token forwarded."""
from __future__ import annotations

import httpx
import pytest

from nl2sql_ui.identity import EASY_AUTH_TOKEN, DevTokens, NotSignedIn, resolve

pytestmark = [pytest.mark.env_local, pytest.mark.gate_pr]


class Req:
    def __init__(self, headers: dict[str, str]) -> None:
        self.headers = httpx.Headers(headers)


def test_local_dev_token_is_fetched_once_and_renewed_before_expiry(local_settings) -> None:
    issued = []

    def handler(request):
        issued.append(request.read())
        return httpx.Response(200, json={"access_token": f"t{len(issued)}", "token_type": "Bearer",
                                         "expires_in": 600})

    now = [0.0]
    tokens = DevTokens("http://api.test", "local-dev", transport=httpx.MockTransport(handler), ttl_s=600,
                       clock=lambda: now[0])
    ident = resolve(local_settings, None, tokens)
    assert ident.display_name == "local-dev" and ident.token() == "t1" and ident.token() == "t1"
    now[0] = 600 - 119  # inside the renewal margin
    assert ident.token() == "t2"
    assert ident.renew() and ident.token() == "t3"
    assert b'"user_id":"local-dev"' in issued[0].replace(b" ", b"")


def test_azure_forwards_the_easy_auth_token(azure_settings) -> None:
    ident = resolve(azure_settings, Req({EASY_AUTH_TOKEN: "entra-token", "X-MS-CLIENT-PRINCIPAL-NAME": "ana@x"}), None)
    assert ident.token() == "entra-token" and ident.display_name == "ana@x" and ident.renew is None


def test_azure_without_a_token_is_not_signed_in(azure_settings) -> None:
    for req in (None, Req({}), Req({"Authorization": "Bearer forged"})):
        with pytest.raises(NotSignedIn):
            resolve(azure_settings, req, None)
