"""Shared fixtures for the UI. Tests never read the developer's .env or process environment."""
from __future__ import annotations

import pytest

from nl2sql_ui.config import Settings


@pytest.fixture(autouse=True)
def _isolate_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in Settings.model_fields:
        monkeypatch.delenv(name, raising=False)
