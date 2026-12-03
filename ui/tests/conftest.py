"""Shared fixtures for the UI. Tests never read the developer's .env or process environment."""
from __future__ import annotations

import pytest

from nl2sql_ui.config import Settings


@pytest.fixture(autouse=True)
def _isolate_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in Settings.model_fields:
        monkeypatch.delenv(name, raising=False)


# --------------------------------------------------------------------------------------
# The app over the fake API
# --------------------------------------------------------------------------------------
@pytest.fixture
def local_settings() -> Settings:
    return Settings(_env_file=None, APP_ENV="local", API_BASE_URL="http://api.test", UI_LOCAL_USER="local-dev")


@pytest.fixture
def azure_settings() -> Settings:
    return Settings(_env_file=None, APP_ENV="azure", API_BASE_URL="https://api.test", UI_REQUIRE_AUTH=True)


@pytest.fixture
def fake_api():
    from tests.support.fake_api import FakeApi

    api = FakeApi()
    yield api
    assert api.violations == [], api.violations  # every reply the UI saw fits the API's contract


@pytest.fixture
def controller(local_settings, fake_api, tmp_path):
    from nl2sql_ui.app_gradio import UiController

    return UiController(local_settings, transport=fake_api.transport(), download_root=tmp_path / "downloads")
