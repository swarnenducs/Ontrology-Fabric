"""MCP server settings: the single place where ``APP_ENV`` is read in this project (plan.md §1.1).

The MCP server owns the ontology, retrieval (embeddings + Chroma), SQL validation and execution on the
Gold layer, documented procedures and report files. It never sees chat-model, JWT, admin-key or
context-store settings: those belong to the API.

Only the engine factories, the embedding factory and the availability flags below may branch on the
environment. Every other module receives a ``Settings`` object and asks it questions.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parent.parent

AppEnv = Literal["local", "azure"]
_PROVIDER_ID = r"^[a-z][a-z0-9_]*$"  # LangChain provider id, e.g. openai, azure_openai
FabricAuth = Literal["interactive", "service_principal"]

# Names of every setting whose value must never be shown (API-08, KEY-09).
SECRET_SETTING_NAMES: frozenset[str] = frozenset({"EMBED_API_KEY", "AZURE_CLIENT_SECRET"})


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=PROJECT_ROOT / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=True,
        frozen=True,
    )

    # --- Always ---------------------------------------------------------------
    APP_ENV: AppEnv = "local"
    QUERY_ROW_CAP: int = Field(500, ge=1, le=100_000)
    QUERY_TIMEOUT_S: int = Field(60, ge=1, le=3600)

    # --- Embeddings (LangChain init_embeddings provider; same model in every env, C12) --
    EMBED_PROVIDER: str = Field("openai", pattern=_PROVIDER_ID)
    EMBED_MODEL: str = "text-embedding-3-small"  # for azure_openai the deployment name
    EMBED_API_KEY: SecretStr | None = None  # empty: the provider's own env var / Entra (azure_openai)
    AZURE_OPENAI_ENDPOINT: str | None = None
    AZURE_OPENAI_API_VERSION: str | None = None

    # --- azure only: Gold data (Fabric, read-only principal) ---------------------
    FABRIC_SQL_ENDPOINT: str | None = None
    FABRIC_DATABASE: str | None = None
    FABRIC_AUTH: FabricAuth | None = None
    AZURE_CLIENT_ID: str | None = None
    AZURE_TENANT_ID: str | None = None
    AZURE_CLIENT_SECRET: SecretStr | None = None

    # --- local only ---------------------------------------------------------------
    GOLD_DB_PATH: Path = Path("data/gold_dbo.sqlite")

    # --- Local files (both envs) -------------------------------------------------------
    ONTOLOGY_PATH: Path = Path("ontology/fabric_gold_ontology.yml")
    OVERLAYS_DIR: Path = Path("ontology/overlays")
    ONTOLOGY_WAIVERS_PATH: Path = Path("ontology/waivers.yml")
    CHROMA_PATH: Path = Path("data/chroma_ontology_db")
    CHROMA_COLLECTION: str = Field("fabric_gold_ontology", pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{1,510}[A-Za-z0-9]$")
    # Vector hits farther than this cosine distance are dropped (distance = 1 - similarity; plan.md §6.2).
    RETRIEVAL_MAX_DISTANCE: float = Field(0.75, gt=0.0, le=2.0)
    EXPORTS_DIR: Path = Path("data/exports")

    @field_validator("EMBED_API_KEY", "AZURE_CLIENT_SECRET", mode="before")
    @classmethod
    def _empty_secret_is_unset(cls, v: object) -> object:
        """``EMBED_API_KEY=`` in .env means "not set" (fall back to the provider's own auth), not ''."""
        return None if isinstance(v, str) and not v.strip() else v

    @model_validator(mode="after")
    def _validate_environment(self) -> "Settings":
        problems: list[str] = []
        if self.APP_ENV == "azure":
            for name in ("FABRIC_SQL_ENDPOINT", "FABRIC_DATABASE", "FABRIC_AUTH"):
                if not getattr(self, name):
                    problems.append(f"{name} is required when APP_ENV=azure")
            # Questions and ontology text stay in the tenant in azure (plan.md §1.1). Locally any provider works.
            if self.EMBED_PROVIDER != "azure_openai":
                problems.append("EMBED_PROVIDER must be 'azure_openai' when APP_ENV=azure (plan.md §1.1)")
            if self.FABRIC_AUTH == "service_principal":
                for name in ("AZURE_CLIENT_ID", "AZURE_TENANT_ID", "AZURE_CLIENT_SECRET"):
                    if not getattr(self, name):
                        problems.append(f"{name} is required when FABRIC_AUTH=service_principal")
        if self.EMBED_PROVIDER == "azure_openai":
            for name in ("AZURE_OPENAI_ENDPOINT", "AZURE_OPENAI_API_VERSION"):
                if not getattr(self, name):
                    problems.append(f"{name} is required when EMBED_PROVIDER is azure_openai")
        if problems:
            raise ValueError("Invalid configuration:\n  - " + "\n  - ".join(problems))
        return self

    # --- Availability flags & derived values (the only environment-dependent answers) ---
    @property
    def is_local(self) -> bool:
        return self.APP_ENV == "local"

    @property
    def is_azure(self) -> bool:
        return self.APP_ENV == "azure"

    @property
    def procedures_available(self) -> bool:
        """Stored procedures run only against Fabric (plan.md §10)."""
        return self.APP_ENV == "azure"

    @property
    def sql_dialect(self) -> str:
        """Dialect the Gold engine executes. Generation is always T-SQL."""
        return "sqlite" if self.APP_ENV == "local" else "tsql"

    def resolve(self, path: Path) -> Path:
        """Resolve a configured relative path against the project root."""
        return path if path.is_absolute() else PROJECT_ROOT / path

    def public_view(self) -> dict[str, object]:
        """Settings safe to show: no secret values."""
        out: dict[str, object] = {}
        for name in type(self).model_fields:
            value = getattr(self, name)
            if name in SECRET_SETTING_NAMES:
                out[name] = "***set***" if value is not None and value.get_secret_value() else None
            else:
                out[name] = str(value) if isinstance(value, Path) else value
        return out


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Process-wide settings. Tests build their own ``Settings`` instead of using this."""
    return Settings()
