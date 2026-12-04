"""Golden eval for the Fabric Gold NL-to-SQL assistant (Phase 13).

Lives at the repo root (not inside a project). Run with both ``mcp_server`` and ``api`` on
``PYTHONPATH`` (see ``system_tests/``), or via ``python -m eval`` from the repo after putting
those packages on the path.
"""
from __future__ import annotations

from eval.models import EvalSuite, load_suite
from eval.scoring import score_run

__all__ = ["EvalSuite", "load_suite", "score_run"]
