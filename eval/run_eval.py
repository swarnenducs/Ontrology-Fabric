"""CLI: run the golden eval against a live MCP server + real chat model.

Usage (from repo root, with the shared venv)::

    .venv\\Scripts\\python -m eval --mcp-url http://127.0.0.1:8001/mcp
    .venv\\Scripts\\python -m eval --questions Q1,Q10,Q11 --out eval/reports/smoke.json

Needs ``LLM_*`` in ``api/.env`` and a reachable MCP server (``python -m fabric_mcp.server``).
Costs tokens. Writes a JSON report under ``eval/reports/``.
"""
from __future__ import annotations

import argparse
import json
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
EVAL_ROOT = Path(__file__).resolve().parent
for p in (REPO / "api", REPO / "mcp_server", REPO):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))


def _overlay_state() -> str:
    try:
        from fabric_mcp.ontology.loader import get_ontology

        onto = get_ontology()
        views = getattr(getattr(onto, "view_columns", None), "views", None) or {}
        procs = getattr(getattr(onto, "procedure_signatures", None), "procedures", None) or {}
        if views or procs:
            return "with_overlays"
        return "no_overlays"
    except Exception:
        pass
    overlays = REPO / "mcp_server" / "ontology" / "overlays"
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


def _build_workflow(mcp_url: str, tmp: Path):
    from nl2sql_api.config import Settings as ApiSettings
    from nl2sql_api.db import checkpointer as cp
    from nl2sql_api.db.context_engine import get_context_engine, session_factory
    from nl2sql_api.db.migrate import upgrade
    from nl2sql_api.graph.mcp_gateway import HttpMcpGateway
    from nl2sql_api.graph.nodes import Deps
    from nl2sql_api.graph.results import ResultStore
    from nl2sql_api.graph.store import TurnStore
    from nl2sql_api.graph.tokens import TokenCounter
    from nl2sql_api.graph.workflow import Workflow
    from nl2sql_api.llm.factory import LLMConfigError
    from nl2sql_api.prompts.runner import runner_from_settings
    from nl2sql_api.services.context_service import SummaryService

    settings = ApiSettings(
        _env_file=REPO / "api" / ".env",
        MCP_SERVER_URL=mcp_url,
        CONTEXT_DB_PATH=tmp / "ctx.sqlite",
        CHECKPOINT_DB_PATH=tmp / "cp.sqlite",
        RESULTS_DIR=tmp / "results",
        EXPORTS_DIR=tmp / "exports",
    )
    try:
        llm = runner_from_settings(settings)
    except LLMConfigError as exc:
        raise SystemExit(f"Chat model not configured in api/.env: {exc}") from exc
    upgrade(get_context_engine(settings))
    sessions = session_factory(settings)
    results = ResultStore(settings.RESULTS_DIR)
    summaries = SummaryService(settings, sessions, llm, results)
    deps = Deps(
        settings=settings,
        llm=llm,
        mcp=HttpMcpGateway(mcp_url, timeout_s=settings.MCP_TIMEOUT_S),
        store=TurnStore(sessions),
        results=results,
        counter=TokenCounter(settings.LLM_CHAT_MODEL),
        summaries=summaries,
    )
    return Workflow(deps, cp.get_checkpointer(settings)), settings


def _sql_executor(mcp_url: str):
    """Run reference T-SQL through the MCP ``execute_readonly_sql`` tool."""
    from fastmcp import Client

    def execute(sql: str) -> dict:
        async def _call():
            async with Client(mcp_url) as client:
                result = await client.call_tool("execute_readonly_sql", {"sql": sql, "grounding": {}},
                                                raise_on_error=True)
                return result.structured_content or {}

        import anyio

        return anyio.run(_call)

    return execute


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Fabric Gold golden eval (NL-01..NL-06)")
    parser.add_argument("--mcp-url", default="http://127.0.0.1:8001/mcp")
    parser.add_argument("--suite", type=Path, default=EVAL_ROOT / "golden_questions.yml")
    parser.add_argument("--questions", default=None, help="Comma-separated ids (default: all)")
    parser.add_argument("--out", type=Path, default=None)
    parser.add_argument("--app-env", default="local", choices=("local", "azure"))
    parser.add_argument("--no-reference", action="store_true", help="Skip NL-03 reference SQL execution")
    args = parser.parse_args(argv)

    from eval.models import load_suite
    from eval.runner import RunConfig, run_suite

    suite = load_suite(args.suite)
    ids = [x.strip() for x in args.questions.split(",")] if args.questions else None
    overlay = _overlay_state()

    from nl2sql_api.db import checkpointer as cp
    from nl2sql_api.db import context_engine as ce

    tmp = tempfile.mkdtemp(prefix="golden_eval_")
    try:
        workflow, settings = _build_workflow(args.mcp_url, Path(tmp))
        execute = None if args.no_reference or args.app_env != "local" else _sql_executor(args.mcp_url)
        cfg = RunConfig(app_env=args.app_env, overlay_state=overlay, execute_sql=execute)
        report, _ = run_suite(workflow, suite, cfg, question_ids=ids)
    finally:
        cp.close_checkpointers()
        ce.dispose_engines()
        import shutil

        shutil.rmtree(tmp, ignore_errors=True)

    out = args.out if args.out is not None else (
        EVAL_ROOT / "reports" / f"eval_{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}.json")
    if not out.is_absolute():
        out = REPO / out
    out.parent.mkdir(parents=True, exist_ok=True)
    payload = report.to_dict()
    payload["generated_at"] = datetime.now(timezone.utc).isoformat()
    payload["mcp_url"] = args.mcp_url
    out.write_text(json.dumps(payload, indent=2, default=str), encoding="utf-8")

    print(f"overlay_state={overlay} app_env={args.app_env}")
    for m in report.metrics:
        flag = "PASS" if m.passed else "FAIL"
        print(f"  {flag} {m.id}: {m.value} (target {m.target}) — {m.detail}")
    print(f"report: {out}")
    print("PASSED" if report.passed else "FAILED")
    return 0 if report.passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
