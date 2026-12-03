"""Build throw-away copies of the ontology files for fault-injection tests."""
from __future__ import annotations

import copy
import shutil
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

from fabric_mcp.config import PROJECT_ROOT

REAL_ONTOLOGY = PROJECT_ROOT / "ontology" / "fabric_gold_ontology.yml"
REAL_OVERLAYS = PROJECT_ROOT / "ontology" / "overlays"
REAL_WAIVERS = PROJECT_ROOT / "ontology" / "waivers.yml"


@lru_cache(maxsize=1)
def _raw() -> dict[str, Any]:
    return yaml.safe_load(REAL_ONTOLOGY.read_text(encoding="utf-8"))


def raw_ontology() -> dict[str, Any]:
    """A fresh deep copy of the real ontology as parsed by yaml.safe_load (split types NOT repaired)."""
    return copy.deepcopy(_raw())


@dataclass
class OntologyFiles:
    ontology: Path
    overlays: Path
    waivers: Path


def write_files(
    tmp_path: Path,
    raw: dict[str, Any] | None = None,
    *,
    waivers: dict[str, Any] | None = None,
    overlays: dict[str, dict[str, Any]] | None = None,
) -> OntologyFiles:
    """Write an ontology (default: the real one), the real overlays (optionally replaced per file name)
    and the real waivers (or ``waivers``) under ``tmp_path``."""
    files = OntologyFiles(tmp_path / "ontology.yml", tmp_path / "overlays", tmp_path / "waivers.yml")
    if raw is None:
        shutil.copyfile(REAL_ONTOLOGY, files.ontology)
    else:
        files.ontology.write_text(yaml.safe_dump(raw, sort_keys=False, allow_unicode=True), encoding="utf-8")
    shutil.copytree(REAL_OVERLAYS, files.overlays)
    for name, content in (overlays or {}).items():
        (files.overlays / name).write_text(yaml.safe_dump(content, sort_keys=False), encoding="utf-8")
    if waivers is None:
        shutil.copyfile(REAL_WAIVERS, files.waivers)
    else:
        files.waivers.write_text(yaml.safe_dump(waivers, sort_keys=False), encoding="utf-8")
    return files


def entity(raw: dict[str, Any], name: str) -> dict[str, Any]:
    return next(e for e in raw["ontology"]["entities"] if e["name"] == name)


def relationship(raw: dict[str, Any], name: str) -> dict[str, Any]:
    return next(r for r in raw["ontology"]["relationships"] if r["name"] == name)


def metric(raw: dict[str, Any], name: str) -> dict[str, Any]:
    return next(m for m in raw["ontology"]["metrics"] if m["name"] == name)
