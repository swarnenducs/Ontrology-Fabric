"""Shared fixtures (validation_plan.md §1, §G).

Every test builds its own ``Settings``: the developer's ``.env`` and process environment
are never read, so results do not depend on the machine.
"""

from __future__ import annotations

import hashlib
import secrets
from dataclasses import dataclass
from pathlib import Path

import pytest

from src.config import Settings
from tests.support.stub_llm import StubLLM
from tests.support.tokens import RsaKey, TokenFactory

TEST_AUDIENCE = "api://fabric-gold-nl2sql-test"
TEST_TENANT_ID = "11111111-2222-3333-4444-555555555555"
TEST_ENTRA_ISSUER = f"https://login.microsoftonline.com/{TEST_TENANT_ID}/v2.0"


# --------------------------------------------------------------------------------------
# Environment isolation
# --------------------------------------------------------------------------------------
@pytest.fixture(autouse=True)
def _isolate_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """Remove every setting name from the process env so only explicit values apply."""
    for name in Settings.model_fields:
        monkeypatch.delenv(name, raising=False)


# --------------------------------------------------------------------------------------
# Admin keys (current + rotating), stored only as hashes in settings
# --------------------------------------------------------------------------------------
@dataclass(frozen=True)
class AdminKey:
    key_id: str
    value: str

    @property
    def sha256(self) -> str:
        return hashlib.sha256(self.value.encode()).hexdigest()

    @property
    def config_entry(self) -> str:
        return f"{self.key_id}:{self.sha256}"


@pytest.fixture(scope="session")
def admin_key_current() -> AdminKey:
    return AdminKey("current", secrets.token_urlsafe(32))


@pytest.fixture(scope="session")
def admin_key_rotating() -> AdminKey:
    return AdminKey("rotating", secrets.token_urlsafe(32))


@pytest.fixture(scope="session")
def jwt_dev_secret() -> str:
    return secrets.token_urlsafe(48)


# --------------------------------------------------------------------------------------
# Settings
# --------------------------------------------------------------------------------------
@pytest.fixture
def local_settings(tmp_path: Path, jwt_dev_secret: str, admin_key_current: AdminKey, admin_key_rotating: AdminKey) -> Settings:
    """APP_ENV=local with a fresh context DB per test (validation_plan.md §1)."""
    return Settings(
        _env_file=None,
        APP_ENV="local",
        LLM_PROVIDER="openai",
        JWT_DEV_SECRET=jwt_dev_secret,
        API_AUDIENCE=TEST_AUDIENCE,
        ADMIN_API_KEY_HASHES=f"{admin_key_current.config_entry},{admin_key_rotating.config_entry}",
        CONTEXT_DB_PATH=tmp_path / "context_store.sqlite",
        EXPORTS_DIR=tmp_path / "exports",
        RESULTS_DIR=tmp_path / "results",
        CHROMA_PATH=tmp_path / "chroma",
    )


AZURE_EXAMPLE_VALUES: dict[str, object] = {
    "APP_ENV": "azure",
    "LLM_PROVIDER": "azure_openai",
    "LLM_CHAT_MODEL": "chat-deployment",
    "EMBED_PROVIDER": "azure_openai",
    "EMBED_MODEL": "embed-deployment",
    "AZURE_OPENAI_ENDPOINT": "https://example-resource.openai.azure.com/",
    "AZURE_OPENAI_API_VERSION": "2024-10-21",
    "FABRIC_SQL_ENDPOINT": "example.datawarehouse.fabric.microsoft.com",
    "FABRIC_DATABASE": "gold",
    "FABRIC_AUTH": "interactive",
    "CONTEXT_SQL_SERVER": "example.database.windows.net",
    "CONTEXT_SQL_DATABASE": "context",
    "CONTEXT_SQL_AUTH": "managed_identity",
    "ENTRA_TENANT_ID": TEST_TENANT_ID,
    "API_AUDIENCE": TEST_AUDIENCE,
    "UI_REQUIRE_AUTH": True,
}


@pytest.fixture
def azure_settings(tmp_path: Path, admin_key_current: AdminKey) -> Settings:
    """APP_ENV=azure with example values. Never connects to anything."""
    return Settings(
        _env_file=None,
        **AZURE_EXAMPLE_VALUES,
        ADMIN_API_KEY_HASHES=admin_key_current.config_entry,
        EXPORTS_DIR=tmp_path / "exports",
        RESULTS_DIR=tmp_path / "results",
        CHROMA_PATH=tmp_path / "chroma",
    )


# --------------------------------------------------------------------------------------
# LLM
# --------------------------------------------------------------------------------------
@pytest.fixture
def stub_llm() -> StubLLM:
    return StubLLM()


# --------------------------------------------------------------------------------------
# JWT token factories
# --------------------------------------------------------------------------------------
@pytest.fixture
def local_tokens(local_settings: Settings) -> TokenFactory:
    return TokenFactory(
        audience=local_settings.API_AUDIENCE,
        issuer=local_settings.JWT_LOCAL_ISSUER,
        secret=local_settings.JWT_DEV_SECRET.get_secret_value(),
    )


@pytest.fixture(scope="session")
def entra_signing_key() -> RsaKey:
    return RsaKey.generate()


@pytest.fixture
def entra_jwks(entra_signing_key: RsaKey) -> dict:
    """The JWKS document a mocked Entra endpoint serves (JWT-10, JWT-11)."""
    return {"keys": [entra_signing_key.jwk()]}


@pytest.fixture
def azure_tokens(entra_signing_key: RsaKey) -> TokenFactory:
    return TokenFactory(
        audience=TEST_AUDIENCE,
        issuer=TEST_ENTRA_ISSUER,
        rsa_key=entra_signing_key,
        tenant_id=TEST_TENANT_ID,
    )
