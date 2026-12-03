"""Fixtures for the REST tests (validation_plan.md §C)."""
from __future__ import annotations

import pytest

from nl2sql_api.config import Settings
from nl2sql_api.db import checkpointer as cp
from nl2sql_api.db import context_engine as ce
from tests.support.api_kit import ApiKit, make_api


def rebuilt(settings: Settings, **overrides) -> Settings:
    """A new ``Settings`` (validators run again, so e.g. admin key hashes are re-parsed)."""
    return Settings(_env_file=None, **(settings.model_dump() | overrides))


@pytest.fixture
def make(local_settings, local_tokens):
    """Build an app; with ``azure_settings`` its auth runs as APP_ENV=azure (Entra RS256, mocked JWKS) over the
    local stores. ``overrides`` apply to both settings."""
    built: list[ApiKit] = []

    def build(*, azure_settings=None, azure_tokens=None, jwks_doc=None, llm=None, mcp=None, **overrides) -> ApiKit:
        settings = rebuilt(local_settings, **overrides)
        app_settings = rebuilt(azure_settings, **overrides) if azure_settings is not None else None
        api = make_api(settings, azure_tokens or local_tokens, app_settings=app_settings, jwks_doc=jwks_doc,
                       llm=llm, mcp=mcp)
        built.append(api)
        return api

    yield build
    for api in built:
        api.kit.services.jobs.stop()
    cp.close_checkpointers()
    ce.dispose_engines()


@pytest.fixture
def api(make) -> ApiKit:
    return make()


@pytest.fixture
def azure_api(make, azure_settings, azure_tokens, entra_jwks) -> ApiKit:
    return make(azure_settings=azure_settings, azure_tokens=azure_tokens, jwks_doc=entra_jwks)


@pytest.fixture(params=["local", "azure"])
def env_api(request) -> ApiKit:
    """Runs a test once with local auth (HS256) and once with azure auth (Entra RS256, mocked JWKS)."""
    return request.getfixturevalue("api" if request.param == "local" else "azure_api")
