"""API settings: the single place where ``APP_ENV`` is read in this project (plan.md §1.1).

The API owns the conversation: chat model and prompts, the LangGraph workflow, the context store and
checkpointer, JWT / admin-key auth and the REST routes. Ontology, retrieval, SQL and the Gold data
belong to the MCP server, reached at ``MCP_SERVER_URL``; the UI is a separate app. So this file has no
Gold-data, embedding or UI settings.

Only the engine factories, the checkpointer factory, the LLM factory and the
availability flags below may branch on the environment. Every other module
receives a ``Settings`` object and asks it questions (``settings.is_local``)
instead of reading ``APP_ENV`` itself.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Annotated, ClassVar, Literal

from pydantic import AliasChoices, Field, PrivateAttr, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parent.parent

AppEnv = Literal["local", "azure"]
_PROVIDER_ID = r"^[a-z][a-z0-9_]*$"  # LangChain provider id, e.g. openai, azure_openai, anthropic
ContextSqlAuth = Literal["interactive", "service_principal", "managed_identity"]

_SHA256_HEX = re.compile(r"^[0-9a-f]{64}$")
_KEY_ID = re.compile(r"^[A-Za-z0-9_.-]{1,32}$")

# Names of every setting whose value must never be shown (API-08, KEY-09).
SECRET_SETTING_NAMES: frozenset[str] = frozenset(
    {
        "LLM_API_KEY",
        "MCP_UPLOAD_SECRET",
        "AZURE_CLIENT_SECRET",
        "JWT_DEV_SECRET",
        "ADMIN_API_KEY",
        "ADMIN_JWT_SECRET",
        "ADMIN_API_KEY_HASHES",
    }
)


@dataclass(frozen=True)
class AdminKeyHash:
    """One configured admin key: an id for the audit log and the SHA-256 of the key."""

    key_id: str
    sha256_hex: str


class Settings(BaseSettings):
    """The API's ``.env`` keys (plan.md §3, §11a)."""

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
    QUERY_ROW_CAP: int = Field(500, ge=1, le=100_000)
    QUERY_TIMEOUT_S: int = Field(60, ge=1, le=3600)

    # --- LLM (any LangChain init_chat_model provider; nl2sql_api/llm/factory.py) -------------
    # Provider ids are LangChain's: openai, azure_openai, anthropic, google_genai, mistralai, ollama, ...
    # Each provider needs its integration package installed (langchain-openai is pinned).
    LLM_PROVIDER: str = Field("openai", pattern=_PROVIDER_ID)
    LLM_CHAT_MODEL: str | None = None  # model name; for azure_openai the deployment name
    LLM_API_KEY: SecretStr | None = None  # empty: the provider's own env var / Entra (azure_openai)
    # 0 = most literal, least inventive output (hallucination control). Empty for models that reject it.
    LLM_TEMPERATURE: float | None = Field(0.0, ge=0.0, le=2.0)
    # Same question, same answer as far as the provider allows (OpenAI / Azure OpenAI only). Empty: no seed.
    LLM_SEED: int | None = Field(7, ge=0)
    LLM_TIMEOUT_S: int = Field(60, ge=1, le=600)
    LLM_MAX_RETRIES: int = Field(2, ge=0, le=10)

    # --- azure_openai provider settings ------------------------------------------------
    AZURE_OPENAI_ENDPOINT: str | None = None
    AZURE_OPENAI_API_VERSION: str | None = None

    # --- MCP server (ontology, retrieval, SQL, Gold data, reports) --------------------
    MCP_UPLOAD_SECRET: SecretStr | None = Field(None, min_length=32)
    MCP_SERVER_URL: str = "http://127.0.0.1:8001/mcp"
    MCP_TIMEOUT_S: int = Field(120, ge=1, le=3600)  # per tool call (report rendering is the slowest)
    MCP_AUTH_SCOPE: str | None = None  # azure: Entra scope of the MCP server, e.g. api://<mcp-app-id>/.default

    # --- azure only: context store (Azure SQL Database, read/write principal) ----
    AZURE_CLIENT_ID: str | None = None  # service principal (when CONTEXT_CLIENT_ID is empty)
    AZURE_TENANT_ID: str | None = None
    AZURE_CLIENT_SECRET: SecretStr | None = None
    CONTEXT_SQL_SERVER: str | None = None
    CONTEXT_SQL_DATABASE: str | None = None
    CONTEXT_SQL_AUTH: ContextSqlAuth | None = None
    CONTEXT_CLIENT_ID: str | None = None

    # --- local only ---------------------------------------------------------------
    CONTEXT_DB_PATH: Path = Path("data/context_store.sqlite")
    # LangGraph SqliteSaver keeps its own tables; a separate file keeps the Alembic-managed context schema
    # identical in both backends (CM-07).
    CHECKPOINT_DB_PATH: Path = Path("data/checkpoints.sqlite")

    # --- Local files (both envs) -------------------------------------------------------
    RESULTS_DIR: Path = Path("data/results")  # full (capped) query results, one JSON file per request
    EXPORTS_DIR: Path = Path("data/exports")  # generated PPTX/PDF files, served by the owner-checked route
    # Golden eval suite (Phase 13). Empty → look for eval/golden_questions.yml next to the api/ folder.
    EVAL_QUESTIONS_PATH: Path | None = None

    # --- API auth (plan.md §11a) -----------------------------------------------------
    AUTH_MODE: Literal["default", "single_user"] = "default"
    DEFAULT_USER_ID: str = Field("default_user", pattern=r"^[A-Za-z0-9_.@-]{1,128}$")
    ADMIN_API_KEY: SecretStr | None = None
    ADMIN_JWT_SECRET: SecretStr | None = None
    ADMIN_TOKEN_TTL_SECONDS: int = Field(28800, ge=60, le=604800)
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
    # Method-to-method flow log (graph node / llm / mcp): "manage_context --> intent_router".
    # Env: EXTENSIVE_LOGGING=true  (alias: EXTENSE_LOGGING)
    EXTENSIVE_LOGGING: bool = Field(
        True,
        validation_alias=AliasChoices("EXTENSIVE_LOGGING", "EXTENSE_LOGGING"),
    )
    # When true, NOT_DOCUMENTED chat replies include the ontology-gap / extract-failure detail.
    # Gaps are always written to OntologyBacklog + request logs either way.
    # Env: IPP_ONTO_GAP_SHOW=true. Not ONTOLOGY_*: ontology settings belong to the MCP server, and the API's
    # config test rejects that prefix. The old names still work so existing .env files need no change.
    IPP_ONTO_GAP_SHOW: bool = Field(
        True,
        validation_alias=AliasChoices("IPP_ONTO_GAP_SHOW", "ipp_onto_gap_show",
                                      "ONTOLOGY_GAP_SHOW", "ontology_gap_show"),
    )

    # --- Context window & summaries (plan.md §9.4) ------------------------------------
    CONTEXT_MAX_TOKENS: int = Field(16_000, ge=100)
    CONTEXT_COMPACT_AT: float = Field(0.75, gt=0.0, le=1.0)  # fraction of CONTEXT_MAX_TOKENS
    CONTEXT_KEEP_TURNS: int = Field(4, ge=1)
    SESSION_IDLE_SUMMARY_MIN: int = Field(60, ge=0)  # 0 disables the idle trigger
    SUMMARY_MAX_ATTEMPTS: int = Field(3, ge=1)
    SUMMARY_RETRY_BASE_S: float = Field(1.0, ge=0.0, le=60.0)  # backoff: base, 2*base, 4*base ...
    SUMMARY_LEASE_S: int = Field(120, ge=5, le=3600)  # a crashed summariser frees the session after this
    SUMMARY_JOB_WORKERS: int = Field(2, ge=1, le=16)
    SUMMARY_SWEEP_INTERVAL_S: int = Field(60, ge=5)  # picks up pending jobs and idle sessions
    # Provider rate limit (429): no quick retries; the sweeper tries again after this cool-down (or the
    # provider's Retry-After when longer), and gives up once the session has been quiet this many hours.
    SUMMARY_RATE_LIMIT_COOLDOWN_MIN: int = Field(15, ge=1, le=1440)
    SUMMARY_RATE_LIMIT_GIVE_UP_H: int = Field(24, ge=1, le=720)
    SESSION_LOCK_TTL_S: int = Field(900, ge=30)  # longest a turn may hold its session (then the lock expires)
    RETENTION_DAYS: int = Field(90, ge=1)  # POST /admin/retention/purge: sessions idle or deleted this long
    SQL_MAX_ATTEMPTS: int = Field(3, ge=1)  # generation + corrections, shared by validation and DB errors
    CLARIFY_MAX_ROUNDS: int = Field(3, ge=1)  # clarification questions per turn before giving up
    ANSWER_PREVIEW_ROWS: int = Field(50, ge=1, le=1000)  # rows the answer prompt sees (plan.md §11)
    # Result review: code checks plus one model call ask whether the result answers the question; a no
    # triggers one corrected query, then a caution note. The reviewer never changes figures.
    ANSWER_REVIEW_ENABLED: bool = True
    # Analyst agent: after grounding, one agent writes, runs, checks and refines the query (tools over MCP)
    # instead of the fixed generate -> validate -> correct -> execute -> review chain. Off until the
    # real-model conversation scores show it is better.
    ANALYST_AGENT_ENABLED: bool = False
    ANALYST_AGENT_MAX_STEPS: int = Field(8, ge=2, le=20)  # model steps per question, finish included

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

        if self.single_user:
            key = self.ADMIN_API_KEY.get_secret_value().strip() if self.ADMIN_API_KEY else ""
            signing = self.ADMIN_JWT_SECRET.get_secret_value().strip() if self.ADMIN_JWT_SECRET else ""
            if self.is_azure and not key:
                problems.append("ADMIN_API_KEY is required in Azure single_user mode")
            if (self.is_azure or self.ADMIN_JWT_SECRET) and len(signing.encode()) < 32:
                problems.append("ADMIN_JWT_SECRET requires at least 32 random bytes")
            if signing and signing == key:
                problems.append("Use a separate ADMIN_JWT_SECRET and ADMIN_API_KEY")
            if self.ADMIN_API_KEY_HASHES and not key:
                problems.append("Set ADMIN_API_KEY for single_user mode instead of ADMIN_API_KEY_HASHES")
        if self.APP_ENV == "local" and not self.single_user:
            secret = self.JWT_DEV_SECRET.get_secret_value() if self.JWT_DEV_SECRET else ""
            if len(secret) < 32:
                problems.append("JWT_DEV_SECRET must be set to at least 32 characters when APP_ENV=local")
        elif self.is_azure:
            problems.extend(self._azure_problems())

        if self.LLM_PROVIDER == "azure_openai":
            for name in ("AZURE_OPENAI_ENDPOINT", "AZURE_OPENAI_API_VERSION"):
                if not getattr(self, name):
                    problems.append(f"{name} is required when LLM_PROVIDER is azure_openai")
        if not self.MCP_SERVER_URL.startswith(("http://", "https://")):
            problems.append("MCP_SERVER_URL must be an http(s) URL")

        if problems:
            raise ValueError("Invalid configuration:\n  - " + "\n  - ".join(problems))
        return self

    def _azure_problems(self) -> list[str]:
        p: list[str] = []
        required = (
            "CONTEXT_SQL_SERVER",
            "CONTEXT_SQL_DATABASE",
            "CONTEXT_SQL_AUTH",
            *(("ENTRA_TENANT_ID",) if not self.single_user or self.CONTEXT_SQL_AUTH == "service_principal" else ()),
            *(("ADMIN_API_KEY_HASHES",) if not self.single_user else ()),
        )
        for name in required:
            if not getattr(self, name):
                p.append(f"{name} is required when APP_ENV=azure")
        # Prompts and query results stay in the tenant in azure (plan.md §1.1). Locally any provider works.
        if self.LLM_PROVIDER != "azure_openai":
            p.append("LLM_PROVIDER must be 'azure_openai' when APP_ENV=azure (plan.md §1.1)")
        if not self.LLM_CHAT_MODEL:
            p.append("LLM_CHAT_MODEL (the Azure OpenAI chat deployment) is required when APP_ENV=azure")
        if not self.embedded_mcp and not self.MCP_SERVER_URL.startswith("https://"):
            p.append("MCP_SERVER_URL must use https when APP_ENV=azure")
        if not self.embedded_mcp and not self.MCP_AUTH_SCOPE:
            p.append("MCP_AUTH_SCOPE (Entra scope of the MCP server) is required when APP_ENV=azure")
        if self.JWT_DEV_SECRET is not None:
            # Development signing keys never belong in Azure.
            p.append("JWT_DEV_SECRET must not be set when APP_ENV=azure")
        if not self.API_AUDIENCE:
            p.append("API_AUDIENCE is required when APP_ENV=azure")
        if self.CONTEXT_SQL_AUTH == "service_principal":
            if not (self.CONTEXT_CLIENT_ID or self.AZURE_CLIENT_ID):
                p.append("CONTEXT_CLIENT_ID (or AZURE_CLIENT_ID) is required when CONTEXT_SQL_AUTH=service_principal")
            if not self.AZURE_CLIENT_SECRET:
                p.append("AZURE_CLIENT_SECRET is required when CONTEXT_SQL_AUTH=service_principal")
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
    def environment(self) -> AppEnv:
        """The environment's name, for responses (``/v1/me``, ``/admin/config``)."""
        return self.APP_ENV

    @property
    def single_user(self) -> bool:
        return self.AUTH_MODE == "single_user"

    @property
    def dev_token_route_enabled(self) -> bool:
        """``POST /auth/dev-token`` exists only in local (plan.md §11a, JWT-13)."""
        return self.is_local and not self.single_user

    @property
    def docs_public(self) -> bool:
        """``/docs`` is open in local and admin-only in azure (SEC-07)."""
        return self.APP_ENV == "local"

    @property
    def accepted_jwt_algorithms(self) -> tuple[str, ...]:
        return ("HS256",) if self.is_local or self.single_user else ("RS256",)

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

    @field_validator("LLM_API_KEY", "AZURE_CLIENT_SECRET", mode="before")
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
