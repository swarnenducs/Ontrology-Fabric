"""Engine factory (fabric_mcp/sql/engine.py). The Fabric engine is built offline with a fake credential: no network."""
from __future__ import annotations

import struct
from types import SimpleNamespace

import pytest

from fabric_mcp.config import Settings
from fabric_mcp.sql import engine as eng

pytestmark = [pytest.mark.env_local, pytest.mark.gate_pr]


class FakeCredential:
    def __init__(self) -> None:
        self.scopes: list[str] = []

    def get_token(self, scope: str):
        self.scopes.append(scope)
        return SimpleNamespace(token="fake-token")


def test_odbc_string_is_read_only_and_encrypted(azure_settings: Settings) -> None:
    s = eng.fabric_odbc_string(azure_settings)
    assert "ApplicationIntent=ReadOnly" in s and "Encrypt=yes" in s and "TrustServerCertificate=no" in s
    assert f"Server=tcp:{azure_settings.FABRIC_SQL_ENDPOINT},1433" in s
    assert "PWD" not in s.upper() and "UID" not in s.upper()  # token auth only, no password in the string


def test_token_struct_layout() -> None:
    raw = eng._token_struct("abc")
    assert struct.unpack("<i", raw[:4])[0] == 6 and raw[4:] == "abc".encode("utf-16-le")


def test_fabric_engine_injects_token_on_connect(azure_settings: Settings) -> None:
    pytest.importorskip("pyodbc")
    cred = FakeCredential()
    engine = eng.fabric_engine(azure_settings, credential=cred)
    assert engine.dialect.name == "mssql" and engine.dialect.driver == "pyodbc"
    assert cred.scopes == []  # building the engine does not connect or fetch a token
    cparams: dict = {}
    engine.dialect.dispatch.do_connect(engine.dialect, None, [], cparams)  # DialectEvents live on the dialect
    assert cred.scopes == [eng.FABRIC_SCOPE]
    assert cparams["attrs_before"] == {eng.SQL_COPT_SS_ACCESS_TOKEN: eng._token_struct("fake-token")}


@pytest.mark.parametrize("auth, cls", [
    ("cli", "AzureCliCredential"),
    ("managed_identity", "ManagedIdentityCredential"),
    ("interactive", "InteractiveBrowserCredential"),
    ("service_principal", "ClientSecretCredential"),
])
def test_fabric_credential_modes(azure_settings: Settings, auth: str, cls: str) -> None:
    from pydantic import SecretStr

    s = azure_settings.model_copy(update={
        "FABRIC_AUTH": auth,
        "AZURE_CLIENT_ID": "00000000-0000-0000-0000-000000000001",
        "AZURE_TENANT_ID": azure_settings.AZURE_TENANT_ID,
        "AZURE_CLIENT_SECRET": SecretStr("secret-value"),
    })
    cred = eng._fabric_credential(s)
    assert type(cred).__name__ == cls


def test_fabric_default_prefers_cli_chain(azure_settings: Settings) -> None:
    s = azure_settings.model_copy(update={"FABRIC_AUTH": "default", "FABRIC_PREFER_CLI_CREDENTIAL": True})
    cred = eng._fabric_credential(s)
    assert type(cred).__name__ == "ChainedTokenCredential"


def test_fabric_default_without_cli_prefer(azure_settings: Settings) -> None:
    s = azure_settings.model_copy(update={"FABRIC_AUTH": "default", "FABRIC_PREFER_CLI_CREDENTIAL": False})
    cred = eng._fabric_credential(s)
    assert type(cred).__name__ == "DefaultAzureCredential"


def test_gold_engine_is_cached_per_source(azure_settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    built: list[Settings] = []
    monkeypatch.setattr(eng, "_engines", {})
    monkeypatch.setattr(eng, "fabric_engine", lambda s: built.append(s) or object())
    first = eng.gold_engine(azure_settings)
    assert eng.gold_engine(azure_settings) is first and len(built) == 1
    other = azure_settings.model_copy(update={"FABRIC_DATABASE": "other_db"})
    assert eng.gold_engine(other) is not first and len(built) == 2


def test_local_engine_never_used_in_azure(azure_settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(eng, "_engines", {})
    monkeypatch.setattr(eng, "fabric_engine", lambda s: "fabric")
    monkeypatch.setattr(eng, "local_engine", lambda p: pytest.fail("local engine built in azure"))
    assert eng.gold_engine(azure_settings) == "fabric"
