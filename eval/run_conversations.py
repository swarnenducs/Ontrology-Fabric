"""Conversation accuracy: multi-turn cases (``conversation_cases.yml``) against the real chat model.

Usage (repo root, shared venv; needs LLM_* in api/.env and the MCP server on :8001)::

    .venv\\Scripts\\python -m eval.run_conversations
    .venv\\Scripts\\python -m eval.run_conversations --cases C01,C04 --out eval/reports/conv_smoke.json

Prints one line per turn and a score; writes a JSON report under ``eval/reports/``. Costs tokens.
The judging (``observe`` / ``check_turn``) is plain code, unit-tested in ``eval/tests``.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import tempfile
import time
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml

EVAL_ROOT = Path(__file__).resolve().parent
REPO = EVAL_ROOT.parent

# Same rule the API uses for business wording (nl2sql_api.graph.nodes._TECH_TERMS), kept here so the
# judge does not depend on the code it judges.
TECH = re.compile(r"\b(?:dbo|ml_pricing)\.\w+|\b(?:fact|dim|gld|vw|usp|xref)_\w+|\b[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+\b"
                  r"|\bSELECT\b|\bJOIN\b|\bWHERE\b|\bSQL\b")
_DETAILS_LINE = re.compile(r"^.*under \*\*Details\*\*.*$", re.M)  # the app's own pointer to the technical view

ROUTES = {"explain_previous": "explain", "draft_email": "email", "full_results": "excel", "help": "help",
          "describe_object": "describe"}


@dataclass
class Observed:
    route: str
    status: str
    answer: str
    sql: str | None
    first_column: list[str] = field(default_factory=list)  # values of a one-column result (preview)
    columns: int = 0


@dataclass
class TurnResult:
    case: str
    turn: int
    say: str
    passed: bool
    problems: list[str]
    route: str
    status: str
    sql: str | None
    answer: str


def observe(intent: str | None, calls: list[dict[str, Any]], status: str, answer: str | None,
            payload: dict[str, Any] | None, trace: dict[str, Any] | None) -> Observed:
    """What one turn did, from the workflow's state, call log and typed answer."""
    names = {c.get("name") for c in calls or []}
    if intent in ROUTES:
        route = ROUTES[intent]
    elif "resolve_ontology" in names or "execute_readonly_sql" in names:
        route = "new_query"  # went back to the documented data
    elif intent == "result_followup":
        route = "from_previous"
    else:
        route = intent or "unknown"
    first: list[str] = []
    n_cols = 0
    for b in (payload or {}).get("blocks") or []:
        if b.get("type") == "list":
            first, n_cols = [str((i or {}).get("d")) for i in b.get("items") or []], 1
            break
        if b.get("type") == "table":
            n_cols = len(b.get("columns") or [])
            if n_cols == 1:
                first = [str((r[0] or {}).get("d")) for r in b.get("rows") or [] if r]
            break
    return Observed(route=route, status=status, answer=answer or "", sql=(trace or {}).get("sql"),
                    first_column=first, columns=n_cols)


def check_turn(expect: dict[str, Any], seen: Observed) -> list[str]:
    """Problems with one turn (empty = pass)."""
    problems = []
    if expect.get("route") and seen.route != expect["route"]:
        problems.append(f"route {seen.route}, expected {expect['route']}")
    status = expect.get("status", "any")
    if status != "any" and seen.status != {"answered": "answered"}.get(status, status):
        problems.append(f"status {seen.status}, expected {status}")
    if expect.get("sql_has_any"):
        sql = (seen.sql or "").upper()
        if not any(s.upper() in sql for s in expect["sql_has_any"]):
            problems.append(f"SQL lacks any of {expect['sql_has_any']}" + ("" if seen.sql else " (no SQL ran)"))
    if expect.get("no_repeats") and len(seen.first_column) >= 4:
        distinct = len(set(seen.first_column))
        if distinct < len(seen.first_column):
            problems.append(f"one-column result repeats values ({distinct} distinct in {len(seen.first_column)})")
    low = seen.answer.lower()
    for text in expect.get("answer_has") or []:
        if text.lower() not in low:
            problems.append(f"reply lacks {text!r}")
    for text in expect.get("answer_not") or []:
        if text.lower() in low:
            problems.append(f"reply contains {text!r}")
    if expect.get("no_tech_words"):
        tech = sorted(set(TECH.findall(_DETAILS_LINE.sub("", seen.answer))))
        if tech:
            problems.append(f"technical words: {', '.join(tech[:5])}")
    return problems


def load_cases(path: Path) -> list[dict[str, Any]]:
    return list((yaml.safe_load(path.read_text(encoding="utf-8")) or {}).get("cases") or [])


def _text_of(outcome: Any) -> str:
    """The reply as the user reads it: every block's text, not only the short ``answer`` field."""
    parts = []
    for b in (getattr(outcome, "payload", None) or {}).get("blocks") or []:
        for key in ("markdown", "message", "body_text", "question"):
            if b.get(key):
                parts.append(str(b[key]))
        if b.get("type") == "email" and b.get("subject"):
            parts.append(f"Subject: {b['subject']}")
    return "\n\n".join(parts) or (getattr(outcome, "answer", None) or "")


def run_cases(workflow: Any, cases: list[dict[str, Any]], *, pause_s: float = 1.0,
              echo=print) -> list[TurnResult]:
    from nl2sql_api.graph.workflow import Workflow

    out: list[TurnResult] = []
    for case in cases:
        sid, user = f"conv-{uuid.uuid4().hex[:10]}", "eval-user"
        for i, turn in enumerate(case["turns"], 1):
            try:
                outcome = workflow.run_turn(sid, user, turn["say"])
                state = workflow.graph.get_state(Workflow.config(sid, user)).values
                seen = observe(state.get("intent"), outcome.calls, outcome.status, _text_of(outcome),
                               outcome.payload, outcome.trace)
                problems = check_turn(turn.get("expect") or {}, seen)
            except Exception as exc:  # noqa: BLE001 - a crash is a failed turn, the run goes on
                seen = Observed(route="error", status="error", answer=f"{type(exc).__name__}: {exc}", sql=None)
                problems = [f"crashed: {type(exc).__name__}: {exc}"]
            res = TurnResult(case["id"], i, turn["say"], not problems, problems, seen.route, seen.status,
                             seen.sql, seen.answer[:600])
            out.append(res)
            echo(f"{'PASS' if res.passed else 'FAIL'} {case['id']}.{i} [{seen.route}/{seen.status}] {turn['say'][:60]}"
                 + ("" if res.passed else "\n      - " + "\n      - ".join(problems)))
            time.sleep(pause_s)
    return out


def main(argv: list[str] | None = None) -> int:
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]
    parser = argparse.ArgumentParser(description="Conversation accuracy against the real chat model")
    parser.add_argument("--mcp-url", default="http://127.0.0.1:8001/mcp")
    parser.add_argument("--cases-file", type=Path, default=EVAL_ROOT / "conversation_cases.yml")
    parser.add_argument("--cases", default=None, help="Comma-separated case ids (default: all)")
    parser.add_argument("--out", type=Path, default=None)
    parser.add_argument("--label", default="run", help="Name for the report file (e.g. baseline, after)")
    args = parser.parse_args(argv)

    from eval.run_eval import _build_workflow
    from nl2sql_api.db import checkpointer as cp
    from nl2sql_api.db import context_engine as ce

    cases = load_cases(args.cases_file)
    if args.cases:
        wanted = {c.strip() for c in args.cases.split(",")}
        cases = [c for c in cases if c["id"] in wanted]
    tmp = tempfile.mkdtemp(prefix="conv_eval_")
    try:
        workflow, settings = _build_workflow(args.mcp_url, Path(tmp))
        results = run_cases(workflow, cases)
    finally:
        cp.close_checkpointers()
        ce.dispose_engines()
    turns_ok = sum(r.passed for r in results)
    case_ids = [c["id"] for c in cases]
    cases_ok = sum(all(r.passed for r in results if r.case == cid) for cid in case_ids)
    print(f"\nTurns passed: {turns_ok}/{len(results)}   Conversations fully right: {cases_ok}/{len(case_ids)}")
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out = args.out or EVAL_ROOT / "reports" / f"conversations_{args.label}_{stamp}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({
        "label": args.label, "model": settings.LLM_CHAT_MODEL, "temperature": settings.LLM_TEMPERATURE,
        "seed": getattr(settings, "LLM_SEED", None), "turns_passed": turns_ok, "turns": len(results),
        "cases_passed": cases_ok, "cases": len(case_ids), "results": [asdict(r) for r in results]},
        indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"Report: {out}")
    return 0 if turns_ok == len(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
