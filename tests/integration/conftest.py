"""Shared fixtures for integration tests that need a seeded mirror."""
from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

from scripts.seed_gold_mirror import seed
from src.config import Settings
from src.ontology.loader import Ontology, get_ontology


@pytest.fixture(scope="session")
def gold_today(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A mirror seeded with as_of = today, so GETDATE()-relative questions (golden Q8) line up."""
    out = tmp_path_factory.mktemp("gold_today") / "gold_dbo.sqlite"
    seed(out, date.today(), get_ontology())
    return out


@pytest.fixture
def sql_settings(gold_today: Path, jwt_dev_secret: str) -> Settings:
    return Settings(_env_file=None, APP_ENV="local", JWT_DEV_SECRET=jwt_dev_secret, GOLD_DB_PATH=gold_today,
                    QUERY_ROW_CAP=500, QUERY_TIMEOUT_S=10)


@pytest.fixture(scope="session")
def ontology() -> Ontology:
    return get_ontology()
