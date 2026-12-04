"""Offline fabric-drift script against the local SQLite mirror (Phase 14)."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]  # repo root (…/mcp_server/tests/unit → …)
SCRIPT = ROOT / "scripts" / "check_fabric_drift.py"

pytestmark = [pytest.mark.env_local, pytest.mark.gate_pr]


def test_check_fabric_drift_runs_against_local_mirror() -> None:
    assert SCRIPT.is_file()
    proc = subprocess.run(
        [sys.executable, str(SCRIPT)],
        cwd=str(ROOT / "mcp_server"),
        capture_output=True,
        text=True,
        check=False,
        env={**dict(**{k: v for k, v in __import__("os").environ.items()}), "APP_ENV": "local"},
    )
    # 0 = clean, 1 = documented columns missing (still a successful script run)
    assert proc.returncode in (0, 1), proc.stdout + proc.stderr
    assert "Fabric drift check" in proc.stdout
    assert "Ontology objects compared" in proc.stdout
