"""Application settings: the single place where ``APP_ENV`` is read (plan.md §1.1).

Only the engine factories, the checkpointer factory, the LLM factory and the
availability flags below may branch on the environment. Every other module
receives a ``Settings`` object and asks it questions (``settings.is_local``,
``settings.procedures_available``) instead of reading ``APP_ENV`` itself.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Literal

from pydantic import Field, PrivateAttr, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parent.parent

AppEnv = Literal["local", "azure"]
_PROVIDER_ID = r"^[a-z][a-z0-9_]*$"  # LangChain provider id, e.g. openai, azure_openai, anthropic
FabricAuth = Literal["interactive", "service_principal"]
ContextSqlAuth = Literal["interactive", "service_principal", "managed_identity"]

_SHA256_HEX = re.compile(r"^[0-9a-f]{64}$")
_KEY_ID = re.compile(r"^[A-Za-z0-9_.-]{1,32}$")

# Names of every setting whose value must never be shown (API-08, KEY-09).
SECRET_SETTING_NAMES: frozenset[str] = frozenset(
    {
        "LLM_API_KEY",
        "EMBED_API_KEY",
        "AZURE_CLIENT_SECRET",
        "JWT_DEV_SECRET",
        "ADMIN_API_KEY_HASHES",
    }
)


@dataclass(frozen=True)
class AdminKeyHash:
    """One configured admin key: an id for the audit log and the SHA-256 of the key."""

    key_id: str
    sha256_hex: str


class Settings(BaseSettings):
    """Every ``.env`` key from plan.md §3, §11a and plan_ui.md §9."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=True,
        frozen=True,
    )

    # --- Always ---------------------------------------------------------------
    APP_ENV: AppEnv = "local"
    QUERY_ROW_CAP: int = Field(500, ge=1, le=100_000)
    QUERY_TIMEOUT_S: int = Field(60, ge=1, le=3600)

    # --- LLM (any LangChain init_chat_model provider; src/llm/factory.py) -------------
    # Provider ids are LangChain's: openai, azure_openai, anthropic, google_genai, mistralai, ollama, ...
    # Each provider needs its integration package installed (langchain-openai is pinned).
    LLM_PROVIDER: str = Field("openai", pattern=_PROVIDER_ID)
    LLM_CHAT_MODEL: str | None = None  # model name; for azure_openai the deployment name
    LLM_API_KEY: SecretStr | None = None  # empty: the provider's own env var / Entra (azure_openai)
    LLM_TEMPERATURE: float | None = Field(0.0, ge=0.0, le=2.0)
    LLM_TIMEOUT_S: int = Field(60, ge=1, le=600)
    LLM_MAX_RETRIES: int = Field(2, ge=0, le=10)

    # --- Embeddings (LangChain init_embeddings provider; same model in every env, C12) --
    EMBED_PROVIDER: str = Field("openai", pattern=_PROVIDER_ID)
    EMBED_MODEL: str = "text-embedding-3-small"  # for azure_openai the deployment name
    EMBED_API_KEY: SecretStr | None = None  # empty: LLM_API_KEY when the providers match

    # --- azure_openai provider settings (chat and/or embeddings) ------------------------
    AZURE_OPENAI_ENDPOINT: str | None = None
    AZURE_OPENAI_API_VERSION: str | None = None

    # --- azure only: Gold data (Fabric, read-only principal) ---------------------
    FABRIC_SQL_ENDPOINT: str | None = None
    FABRIC_DATABASE: str | None = None
    FABRIC_AUTH: FabricAuth | None = None
    AZURE_CLIENT_ID: str | None = None
    AZURE_TENANT_ID: str | None = None
    AZURE_CLIENT_SECRET: SecretStr | None = None

    # --- azure only: context store (Azure SQL Database, read/write principal) ----
    CONTEXT_SQL_SERVER: str | None = None
    CONTEXT_SQL_DATABASE: str | None = None
    CONTEXT_SQL_AUTH: ContextSqlAuth | None = None
    CONTEXT_CLIENT_ID: str | None = None

    # --- local only ---------------------------------------------------------------
    CONTEXT_DB_PATH: Path = Path("data/context_store.sqlite")
    # LangGraph SqliteSaver keeps its own tables; a separate file keeps the Alembic-managed context schema
    # identical in both backends (CM-07).
    CHECKPOINT_DB_PATH: Path = Path("data/checkpoints.sqlite")
    GOLD_DB_PATH: Path = Path("data/gold_dbo.sqlite")

    # --- Local files (both envs, plan.md §1.1) -------------------------------------
    ONTOLOGY_PATH: Path = Path("ontology/fabric_gold_ontology.yml")
    OVERLAYS_DIR: Path = Path("ontology/overlays")
    ONTOLOGY_WAIVERS_PATH: Path = Path("ontology/waivers.yml")
    CHROMA_PATH: Path = Path("data/chroma_ontology_db")
    CHROMA_COLLECTION: str = Field("fabric_gold_ontology", pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{1,510}[A-Za-z0-9]$")
    # Vector hits farther than this cosine distance are dropped (distance = 1 - similarity; plan.md §6.2).
    RETRIEVAL_MAX_DISTANCE: float = Field(0.75, gt=0.0, le=2.0)
    EXPORTS_DIR: Path = Path("data/exports")
    RESULTS_DIR: Path = Path("data/results")

    # --- API auth (plan.md §11a) -----------------------------------------------------
    JWT_DEV_SECRET: SecretStr | None = None  # local only; HS256
    JWT_LOCAL_ISSUER: str = "urn:fabric-gold-nl2sql:local-dev"
    JWT_LEEWAY_S: int = Field(60, ge=0, le=300)
    JWKS_REFRESH_MIN_INTERVAL_S: int = Field(300, ge=10)
    ENTRA_TENANT_ID: str | None = None
    API_AUDIENCE: str = "api://fabric-gold-nl2sql"
    ADMIN_API_KEY_HASHES: SecretStr | None = None  # "key_id:sha256hex,key_id:sha256hex"

    # --- API hardening ---------------------------------------------------------------
    RATE_LIMIT_MESSAGES_PER_MIN: int = Field(20, ge=1)
    RATE_LIMIT_ADMIN_PER_MIN: int = Field(30, ge=1)
    CORS_ALLOWED_ORIGINS: Annotated[list[str], NoDecode] = Field(default_factory=lambda: ["http://127.0.0.1:7860"])

    # --- Context window & summaries (plan.md §9.4) ------------------------------------
    CONTEXT_MAX_TOKENS: int = Field(16_000, ge=100)
    CONTEXT_COMPACT_AT: float = Field(0.75, gt=0.0, le=1.0)  # fraction of CONTEXT_MAX_TOKENS
    CONTEXT_KEEP_TURNS: int = Field(4, ge=1)
    SESSION_IDLE_SUMMARY_MIN: int = Field(60, ge=0)  # 0 disables the idle trigger
    SUMMARY_MAX_ATTEMPTS: int = Field(3, ge=1)
    SQL_MAX_ATTEMPTS: int = Field(3, ge=1)

    # --- UI (plan_ui.md §9) --------------------------------------------------------------
    UI_HOST: str = "127.0.0.1"
    UI_PORT: int = Field(7860, ge=1, le=65535)
    UI_TITLE: str = "Gold Layer Assistant"
    UI_LOCAL_USER: str = "local-dev"
    UI_REQUIRE_AUTH: bool = False
    UI_MAX_TABLE_ROWS: int = Field(500, ge=1)
    UI_HISTORY_PAGE_SIZE: int = Field(50, ge=1)

    _admin_keys: tuple[AdminKeyHash, ...] = PrivateAttr(default=())

    # ------------------------------------------------------------------------------------
    # Field-level validation
    # ------------------------------------------------------------------------------------
    @field_validator("CORS_ALLOWED_ORIGINS", mode="before")
    @classmethod
    def _split_origins(cls, v: object) -> object:
        if isinstance(v, str) and not v.strip().startswith("["):
            return [o.strip() for o in v.split(",") if o.strip()]
        return v

    @field_validator("CORS_ALLOWED_ORIGINS")
    @classmethod
    def _no_wildcard_origin(cls, v: list[str]) -> list[str]:
        if any(o == "*" for o in v):
            raise ValueError("CORS_ALLOWED_ORIGINS must list the UI origin; '*' is not allowed")
        return v

    # ------------------------------------------------------------------------------------
    # Cross-field validation
    # ------------------------------------------------------------------------------------
    @model_validator(mode="after")
    def _validate_environment(self) -> "Settings":
        problems: list[str] = []
        self._parse_admin_key_hashes(problems)

        if self.APP_ENV == "local":
            secret = self.JWT_DEV_SECRET.get_secret_value() if self.JWT_DEV_SECRET else ""
            if len(secret) < 32:
                problems.append("JWT_DEV_SECRET must be set to at least 32 characters when APP_ENV=local")
        else:
            problems.extend(self._azure_problems())

        if "azure_openai" in (self.LLM_PROVIDER, self.EMBED_PROVIDER):
            for name in ("AZURE_OPENAI_ENDPOINT", "AZURE_OPENAI_API_VERSION"):
                if not getattr(self, name):
                    problems.append(f"{name} is required when LLM_PROVIDER or EMBED_PROVIDER is azure_openai")

        if problems:
            raise ValueError("Invalid configuration:\n  - " + "\n  - ".join(problems))
        return self

    def _azure_problems(self) -> list[str]:
        p: list[str] = []
        required = (
            "FABRIC_SQL_ENDPOINT",
            "FABRIC_DATABASE",
            "FABRIC_AUTH",
            "CONTEXT_SQL_SERVER",
            "CONTEXT_SQL_DATABASE",
            "CONTEXT_SQL_AUTH",
            "ENTRA_TENANT_ID",
            "ADMIN_API_KEY_HASHES",
        )
        for name in required:
            if not getattr(self, name):
                p.append(f"{name} is required when APP_ENV=azure")
        # Prompts and query results stay in the tenant in azure (plan.md §1.1). Locally any provider works.
        if self.LLM_PROVIDER != "azure_openai":
            p.append("LLM_PROVIDER must be 'azure_openai' when APP_ENV=azure (plan.md §1.1)")
        if self.EMBED_PROVIDER != "azure_openai":
            p.append("EMBED_PROVIDER must be 'azure_openai' when APP_ENV=azure (plan.md §1.1)")
        if not self.LLM_CHAT_MODEL:
            p.append("LLM_CHAT_MODEL (the Azure OpenAI chat deployment) is required when APP_ENV=azure")
        if not self.UI_REQUIRE_AUTH:
            p.append("UI_REQUIRE_AUTH must be true when APP_ENV=azure (plan_ui.md §7)")
        if self.JWT_DEV_SECRET is not None:
            # Only RS256 Entra tokens are accepted in azure (JWT-10); a dev secret must not exist there.
            p.append("JWT_DEV_SECRET must not be set when APP_ENV=azure")
        if not self.API_AUDIENCE:
            p.append("API_AUDIENCE is required when APP_ENV=azure")
        if self.FABRIC_AUTH == "service_principal":
            for name in ("AZURE_CLIENT_ID", "AZURE_TENANT_ID", "AZURE_CLIENT_SECRET"):
                if not getattr(self, name):
                    p.append(f"{name} is required when FABRIC_AUTH=service_principal")
        if self.CONTEXT_SQL_AUTH == "service_principal":
            if not (self.CONTEXT_CLIENT_ID or self.AZURE_CLIENT_ID):
                p.append("CONTEXT_CLIENT_ID (or AZURE_CLIENT_ID) is required when CONTEXT_SQL_AUTH=service_principal")
            if not self.AZURE_CLIENT_SECRET:
                p.append("AZURE_CLIENT_SECRET is required when CONTEXT_SQL_AUTH=service_principal")
        if self.UI_HOST in ("0.0.0.0", "::") and not self.UI_REQUIRE_AUTH:
            p.append("UI_HOST may bind all interfaces only with UI_REQUIRE_AUTH=true")
        return p

    def _parse_admin_key_hashes(self, problems: list[str]) -> None:
        self._admin_keys = ()
        if self.ADMIN_API_KEY_HASHES is None:
            return
        raw = self.ADMIN_API_KEY_HASHES.get_secret_value()
        keys: list[AdminKeyHash] = []
        for entry in (e.strip() for e in raw.split(",")):
            if not entry:
                continue
            key_id, sep, digest = entry.partition(":")
            if not sep:
                key_id, digest = "", key_id
            digest = digest.lower()
            if not _SHA256_HEX.match(digest):
                problems.append("ADMIN_API_KEY_HASHES entries must be SHA-256 hex digests (never plain keys)")
                continue
            key_id = key_id or digest[:8]
            if not _KEY_ID.match(key_id):
                problems.append("ADMIN_API_KEY_HASHES key ids must match [A-Za-z0-9_.-]{1,32}")
                continue
            keys.append(AdminKeyHash(key_id=key_id, sha256_hex=digest))
        if len({k.key_id for k in keys}) != len(keys):
            problems.append("ADMIN_API_KEY_HASHES key ids must be unique")
        self._admin_keys = tuple(keys)

    # ------------------------------------------------------------------------------------
    # Availability flags & derived values (the only environment-dependent answers)
    # ------------------------------------------------------------------------------------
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
    def dev_token_route_enabled(self) -> bool:
        """``POST /auth/dev-token`` exists only in local (plan.md §11a, JWT-13)."""
        return self.APP_ENV == "local"

    @property
    def docs_public(self) -> bool:
        """``/docs`` is open in local and admin-only in azure (SEC-07)."""
        return self.APP_ENV == "local"

    @property
    def sql_dialect(self) -> str:
        """Dialect the Gold engine executes. Generation is always T-SQL."""
        return "sqlite" if self.APP_ENV == "local" else "tsql"

    @property
    def accepted_jwt_algorithms(self) -> tuple[str, ...]:
        return ("HS256",) if self.APP_ENV == "local" else ("RS256",)

    @property
    def compact_at_tokens(self) -> int:
        """Compaction runs when history tokens are strictly greater than this (C10)."""
        return int(self.CONTEXT_MAX_TOKENS * self.CONTEXT_COMPACT_AT)

    @property
    def idle_summary_enabled(self) -> bool:
        return self.SESSION_IDLE_SUMMARY_MIN > 0

    @property
    def admin_keys(self) -> tuple[AdminKeyHash, ...]:
        return self._admin_keys

    def resolve(self, path: Path) -> Path:
        """Resolve a configured relative path against the project root."""
        return path if path.is_absolute() else PROJECT_ROOT / path

    @field_validator("LLM_API_KEY", "EMBED_API_KEY", "AZURE_CLIENT_SECRET", mode="before")
    @classmethod
    def _empty_secret_is_unset(cls, v: object) -> object:
        """``LLM_API_KEY=`` in .env means "not set" (fall back to the provider's own auth), not ''."""
        return None if isinstance(v, str) and not v.strip() else v

    def public_view(self) -> dict[str, object]:
        """Settings safe to show to an admin (``/admin/config``): no secret values."""
        out: dict[str, object] = {}
        for name in type(self).model_fields:
            if name in SECRET_SETTING_NAMES:
                secret = getattr(self, name)
                out[name] = "***set***" if secret is not None and secret.get_secret_value() else None
                continue
            value = getattr(self, name)
            out[name] = str(value) if isinstance(value, Path) else value
        return out


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Process-wide settings. Tests build their own ``Settings`` instead of using this."""
    return Settings()
