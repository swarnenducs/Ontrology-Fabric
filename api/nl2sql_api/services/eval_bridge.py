"""Attach the root ``eval/`` package as ``Services.eval_runner`` when the suite file is present.

The eval package lives at the repo root (Phase 7b) and is not an API dependency: we add the repo
root to ``sys.path`` only when wiring the runner. ``POST /admin/eval/run`` stays 503 when the suite
is missing or the import fails.
"""
from __future__ import annotations

import logging
import sys
from pathlib import Path
from typing import Any, Callable

from nl2sql_api.config import PROJECT_ROOT, Settings
from nl2sql_api.graph.workflow import Workflow

log = logging.getLogger(__name__)

EvalRunner = Callable[[], dict[str, Any]]


def default_suite_path(settings: Settings) -> Path | None:
    if settings.EVAL_QUESTIONS_PATH is not None:
        path = settings.resolve(settings.EVAL_QUESTIONS_PATH)
        return path if path.is_file() else None
    candidate = PROJECT_ROOT.parent / "eval" / "golden_questions.yml"  # api/ → repo root
    return candidate if candidate.is_file() else None


def _overlay_state() -> str:
    """Filled overlays have at least one entry under ``views`` / ``procedures`` (not ``{}``)."""
    overlays = PROJECT_ROOT.parent / "mcp_server" / "ontology" / "overlays"
    for name, key in (("view_columns.yml", "views:"), ("procedure_signatures.yml", "procedures:")):
        path = overlays / name
        if not path.is_file():
            continue
        for line in path.read_text(encoding="utf-8").splitlines():
            stripped = line.strip()
            if stripped.startswith(key):
                rest = stripped[len(key):].strip()
                if rest and rest not in ("{}", "[]"):
                    return "with_overlays"
    return "no_overlays"


def _reference_executor(settings: Settings):
    """Best-effort: run reference SQL via the live MCP gateway on the workflow."""

    def execute(sql: str) -> dict[str, Any]:
        # The admin eval runs inside the API process; use a short-lived gateway call.
        from nl2sql_api.graph.mcp_gateway import HttpMcpGateway

        mcp = HttpMcpGateway(settings.MCP_SERVER_URL, timeout_s=settings.MCP_TIMEOUT_S)
        out = mcp.execute_readonly_sql(sql, {})
        if out.status != "ok":
            raise RuntimeError(out.error or out.status)
        return {"columns": list(out.columns), "rows": list(out.rows)}

    return execute


def try_build_eval_runner(settings: Settings, workflow: Workflow) -> EvalRunner | None:
    suite = default_suite_path(settings)
    if suite is None:
        return None
    repo = suite.parent.parent
    if str(repo) not in sys.path:
        sys.path.insert(0, str(repo))
    try:
        from eval.runner import make_api_eval_runner
    except ImportError as exc:
        log.warning("eval package not importable (%s); /admin/eval/run stays unconfigured", exc)
        return None

    def _run() -> dict[str, Any]:
        execute = _reference_executor(settings) if settings.is_local else None
        runner = make_api_eval_runner(
            workflow,
            app_env="local" if settings.is_local else "azure",
            overlay_state=_overlay_state(),
            execute_sql=execute,
            suite_path=suite,
        )
        return runner()

    return _run
