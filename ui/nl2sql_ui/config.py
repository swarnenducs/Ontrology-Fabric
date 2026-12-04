"""UI settings: the single place where ``APP_ENV`` is read in this project (plan_ui.md §9).

The UI is its own process and talks only to the REST API at ``API_BASE_URL`` with the user's JWT.
It never sees database, LLM, ontology or admin-key settings.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parent.parent

AppEnv = Literal["local", "azure"]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=PROJECT_ROOT / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=True,
        frozen=True,
    )

    APP_ENV: AppEnv = "local"
    API_BASE_URL: str = "http://127.0.0.1:8000"  # the REST API (api/ project); also the Local target
    API_TIMEOUT_S: int = Field(120, ge=1, le=600)
    # Optional targets for the header Local / Dev / Prod switcher (blank = that choice is disabled).
    UI_ENV_DEV_URL: str | None = None
    UI_ENV_PROD_URL: str | None = None

    UI_HOST: str = "127.0.0.1"
    UI_PORT: int = Field(7860, ge=1, le=65535)
    UI_TITLE: str = "Gold Layer Assistant"
    UI_LOCAL_USER: str = "local-dev"
    UI_REQUIRE_AUTH: bool = False
    UI_MAX_TABLE_ROWS: int = Field(500, ge=1)
    UI_HISTORY_PAGE_SIZE: int = Field(50, ge=1)

    def env_urls(self) -> dict[str, str]:
        """Targets for the UI env switcher. Local always uses ``API_BASE_URL``."""
        out = {"Local": self.API_BASE_URL.rstrip("/")}
        if self.UI_ENV_DEV_URL:
            out["Dev"] = self.UI_ENV_DEV_URL.rstrip("/")
        if self.UI_ENV_PROD_URL:
            out["Prod"] = self.UI_ENV_PROD_URL.rstrip("/")
        return out

    @model_validator(mode="after")
    def _validate_environment(self) -> "Settings":
        problems: list[str] = []
        if not self.API_BASE_URL.startswith(("http://", "https://")):
            problems.append("API_BASE_URL must be an http(s) URL")
        if self.APP_ENV == "azure":
            if not self.UI_REQUIRE_AUTH:
                problems.append("UI_REQUIRE_AUTH must be true when APP_ENV=azure (plan_ui.md §7)")
            if not self.API_BASE_URL.startswith("https://"):
                problems.append("API_BASE_URL must use https when APP_ENV=azure")
        if self.UI_HOST in ("0.0.0.0", "::") and not self.UI_REQUIRE_AUTH:
            problems.append("UI_HOST may bind all interfaces only with UI_REQUIRE_AUTH=true")
        if problems:
            raise ValueError("Invalid configuration:\n  - " + "\n  - ".join(problems))
        return self

    @property
    def is_local(self) -> bool:
        return self.APP_ENV == "local"

    @property
    def dev_login(self) -> bool:
        """Locally the UI asks the API's dev-token route for a token as ``UI_LOCAL_USER``."""
        return self.APP_ENV == "local"


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Process-wide settings. Tests build their own ``Settings`` instead of using this."""
    return Settings()
