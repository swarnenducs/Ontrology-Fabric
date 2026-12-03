"""This project shares no code with the other projects: it must be movable to its own repository.

Fails when any module here imports another project's package or reaches outside the project folder.
"""
from __future__ import annotations

import ast
from pathlib import Path

import pytest

pytestmark = [pytest.mark.env_local, pytest.mark.gate_pr]

PROJECT = Path(__file__).resolve().parents[1]
OWN = "nl2sql_ui"
OTHERS = {'nl2sql_api', 'fabric_mcp'}


def _python_files():
    for path in PROJECT.rglob("*.py"):
        if not {".venv", "__pycache__", "data"} & set(path.relative_to(PROJECT).parts):
            yield path


def test_no_imports_from_other_projects() -> None:
    offenders = []
    for path in _python_files():
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            names = [a.name for a in node.names] if isinstance(node, ast.Import) else (
                [node.module or ""] if isinstance(node, ast.ImportFrom) and node.level == 0 else [])
            offenders += [f"{path.relative_to(PROJECT)}:{node.lineno} {n}" for n in names
                          if n.split(".")[0] in OTHERS or n.split(".")[0] == "src"]
    assert offenders == [], offenders


def test_no_paths_outside_the_project() -> None:
    offenders = [f"{p.relative_to(PROJECT)}" for p in _python_files()
                 if p.name != "test_independence.py" and any(s in p.read_text(encoding="utf-8") for s in ("../", "..\\"))]
    assert offenders == [], offenders
