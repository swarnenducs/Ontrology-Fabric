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
from typing import Annotated, ClassVar, Literal

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parent.parent

AppEnv = Literal["local", "azure"]
_PROVIDER_ID = r"^[a-z][a-z0-9_]*$"  # LangChain provider id, e.g. openai, azure_openai
# cli = az login (AzureCliCredential); managed_identity = MI on Azure hosts;
# default = DefaultAzureCredential (+ optional CLI-first chain via FABRIC_PREFER_CLI_CREDENTIAL).
FabricAuth = Literal["interactive", "service_principal", "managed_identity", "cli", "default"]
_LOOPBACK = ("127.0.0.1", "localhost", "::1")

# Names of every setting whose value must never be shown (API-08, KEY-09).
SECRET_SETTING_NAMES: frozenset[str] = frozenset({"EMBED_API_KEY", "AZURE_CLIENT_SECRET", "MCP_UPLOAD_SECRET"})


class Settings(BaseSettings):
    # Only the combined app subclass overrides this. Never configurable via environment.
    embedded_mcp: ClassVar[bool] = False
    model_config = SettingsConfigDict(
        env_file=PROJECT_ROOT / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=True,
        frozen=True,
    )

    # --- Always ---------------------------------------------------------------
    APP_ENV: AppEnv = "local"

    # --- MCP transport (streamable HTTP) -------------------------------------------------
    MCP_HOST: str = "127.0.0.1"  # local: loopback only (no auth); azure: 0.0.0.0 behind Entra auth
    MCP_PORT: int = Field(8001, ge=1, le=65535)
    MCP_PATH: str = Field("/mcp", pattern=r"^/[A-Za-z0-9/_-]*$")
    # azure: callers present an Entra access token for this app (RS256, checked against the tenant's JWKS)
    MCP_AUTH_TENANT_ID: str | None = None
    MCP_UPLOAD_SECRET: SecretStr | None = Field(None, min_length=32)
    MCP_AUTH_AUDIENCE: str | None = None  # the MCP app registration, e.g. api://fabric-gold-mcp
    # client ids (azp / appid claim) allowed to call: the API's managed identity / app registration
    MCP_ALLOWED_CLIENT_IDS: Annotated[list[str], NoDecode] = Field(default_factory=list)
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
    # When FABRIC_AUTH=default: try Azure CLI (az login) before MI/SPN/env — local-friendly, like Fabric-Flow.
    FABRIC_PREFER_CLI_CREDENTIAL: bool = True
    AZURE_CLIENT_ID: str | None = None  # also user-assigned MI client id when FABRIC_AUTH=managed_identity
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
    RETRIEVAL_MODE: Literal["full", "hybrid"] = "hybrid"
    RETRIEVAL_MAX_DISTANCE: float = Field(0.75, gt=0.0, le=2.0)

    # --- Reports (rendered in memory and returned to the caller; the server keeps no files) ----
    REPORT_CONFIDENTIALITY_TEXT: str = Field(
        "Confidential - contains commercially sensitive pricing data. Internal use only.", min_length=10)
    REPORT_PPT_TABLE_ROWS: int = Field(60, ge=1, le=500)  # rows shown per table in a deck (PDF shows all)

    @field_validator("EMBED_API_KEY", "AZURE_CLIENT_SECRET", mode="before")
    @classmethod
    def _empty_secret_is_unset(cls, v: object) -> object:
        """``EMBED_API_KEY=`` in .env means "not set" (fall back to the provider's own auth), not ''."""
        return None if isinstance(v, str) and not v.strip() else v

    @field_validator("MCP_ALLOWED_CLIENT_IDS", mode="before")
    @classmethod
    def _split_ids(cls, v: object) -> object:
        if isinstance(v, str) and not v.strip().startswith("["):
            return [x.strip() for x in v.split(",") if x.strip()]
        return v

    @model_validator(mode="after")
    def _validate_environment(self) -> "Settings":
        problems: list[str] = []
        if self.APP_ENV == "local" and self.MCP_HOST not in _LOOPBACK:
            problems.append("MCP_HOST must be a loopback address when APP_ENV=local (the local server has no auth)")
        if self.APP_ENV == "azure":
            if not self.embedded_mcp:
                for name in ("MCP_AUTH_TENANT_ID", "MCP_AUTH_AUDIENCE"):
                    if not getattr(self, name):
                        problems.append(f"{name} is required when APP_ENV=azure (callers must present Entra tokens)")
                if not self.MCP_ALLOWED_CLIENT_IDS:
                    problems.append("MCP_ALLOWED_CLIENT_IDS is required when APP_ENV=azure (the API's client id)")
            for name in ("FABRIC_SQL_ENDPOINT", "FABRIC_DATABASE", "FABRIC_AUTH"):
                if not getattr(self, name):
                    problems.append(f"{name} is required when APP_ENV=azure")
            # Questions and ontology text stay in the tenant in azure (plan.md §1.1). Locally any provider works.
            if self.RETRIEVAL_MODE == "hybrid" and self.EMBED_PROVIDER != "azure_openai":
                problems.append("EMBED_PROVIDER must be 'azure_openai' when APP_ENV=azure (plan.md §1.1)")
            if self.FABRIC_AUTH == "service_principal":
                for name in ("AZURE_CLIENT_ID", "AZURE_TENANT_ID", "AZURE_CLIENT_SECRET"):
                    if not getattr(self, name):
                        problems.append(f"{name} is required when FABRIC_AUTH=service_principal")
            # managed_identity / cli / default / interactive: no client secret required
        if self.RETRIEVAL_MODE == "hybrid" and self.EMBED_PROVIDER == "azure_openai":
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
    def auth_required(self) -> bool:
        """Callers must present an Entra token (azure). Locally the server binds to loopback only."""
        return self.APP_ENV == "azure"

    @property
    def data_mode(self) -> str:
        """Shown in every grounding trace and report: synthetic mirror or real Fabric data."""
        return "local_mirror" if self.APP_ENV == "local" else "fabric"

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
