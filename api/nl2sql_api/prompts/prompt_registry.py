"""Versioned prompt registry loaded from external ``packs/*.md`` (plan.md §7, §9.4).

Edit the markdown under ``nl2sql_api/prompts/packs/``, bump ``version`` in the front matter, then:

    python -m nl2sql_api.prompts.prompt_registry --write

Each pack is exposed as a LangChain ``ChatPromptTemplate`` (Jinja2) via ``PromptSpec.chat_prompt``.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from langchain_core.messages import BaseMessage
from langchain_core.prompts import ChatPromptTemplate
from pydantic import BaseModel

from nl2sql_api.prompts.md_loader import (
    PACKS_DIR,
    build_chat_prompt_template,
    format_pack_messages,
    list_pack_files,
    parse_prompt_markdown,
    resolve_output_model,
)
from nl2sql_api.prompts.models import (
    AnalystConclusion,
    AnswerSynthesis,
    ContextCompactionOutput,
    EmailDraftOutput,
    ExplainTurnOutput,
    GroundingResult,
    IntentResult,
    ProcedureParams,
    ReportDocumentSpec,
    ResultReview,
    SessionSummaryOutput,
    SqlCorrection,
    SqlGeneration,
)

VERSIONS_FILE = Path(__file__).with_name("prompt_versions.json")

OUTPUT_MODELS: dict[str, type[BaseModel]] = {
    "IntentResult": IntentResult,
    "GroundingResult": GroundingResult,
    "SqlGeneration": SqlGeneration,
    "SqlCorrection": SqlCorrection,
    "ProcedureParams": ProcedureParams,
    "AnswerSynthesis": AnswerSynthesis,
    "ReportDocumentSpec": ReportDocumentSpec,
    "SessionSummaryOutput": SessionSummaryOutput,
    "ContextCompactionOutput": ContextCompactionOutput,
    "ExplainTurnOutput": ExplainTurnOutput,
    "EmailDraftOutput": EmailDraftOutput,
    "ResultReview": ResultReview,
    "AnalystConclusion": AnalystConclusion,
}


@dataclass(frozen=True)
class PromptSpec:
    name: str
    version: str
    purpose: str
    system: str
    user: str
    output_model: type[BaseModel]
    inputs: tuple[str, ...]
    source_path: Path | None = None

    def render(self, payload: dict[str, Any]) -> list[tuple[str, str]]:
        """Legacy role/content pairs (tests / callers that expect tuples)."""
        messages = self.format_messages(payload)
        out: list[tuple[str, str]] = []
        for m in messages:
            role = "system" if m.type == "system" else "human"
            out.append((role, str(m.content)))
        return out

    def format_messages(self, payload: dict[str, Any]) -> list[BaseMessage]:
        missing = [k for k in self.inputs if k not in payload]
        if missing:
            raise KeyError(f"{self.name}: missing inputs {missing}")
        unknown = sorted(set(payload) - set(self.inputs))
        if unknown:
            raise KeyError(f"{self.name}: unknown inputs {unknown}")
        return format_pack_messages(self.system, self.user, dict(payload), packs_dir=PACKS_DIR)

    @property
    def chat_prompt(self) -> ChatPromptTemplate:
        """LangChain ``ChatPromptTemplate`` built from the .md system/user bodies."""
        return build_chat_prompt_template(self.system, self.user)

    @property
    def fingerprint(self) -> str:
        schema = json.dumps(self.output_model.model_json_schema(), sort_keys=True)
        blob = json.dumps(
            [self.name, self.version, self.system, self.user, list(self.inputs), schema],
            sort_keys=True,
        )
        return hashlib.sha256(blob.encode()).hexdigest()


def _load_pack(path: Path) -> PromptSpec:
    text = path.read_text(encoding="utf-8")
    meta, system, user = parse_prompt_markdown(text, source_path=path, packs_dir=PACKS_DIR)
    model = resolve_output_model(meta.output_model, OUTPUT_MODELS)
    if meta.name != path.stem:
        raise ValueError(f"{path.name}: front matter name {meta.name!r} must match file stem {path.stem!r}")
    return PromptSpec(
        name=meta.name,
        version=meta.version,
        purpose=meta.purpose,
        system=system,
        user=user,
        output_model=model,
        inputs=meta.inputs,
        source_path=path,
    )


def load_prompts(packs_dir: Path | None = None) -> dict[str, PromptSpec]:
    root = packs_dir or PACKS_DIR
    prompts: dict[str, PromptSpec] = {}
    for path in list_pack_files(root):
        spec = _load_pack(path)
        if spec.name in prompts:
            raise ValueError(f"duplicate prompt name {spec.name}")
        prompts[spec.name] = spec
    if not prompts:
        raise FileNotFoundError(f"no prompt packs found under {root}")
    return prompts


PROMPTS: dict[str, PromptSpec] = load_prompts()


def get_prompt(name: str) -> PromptSpec:
    try:
        return PROMPTS[name]
    except KeyError:
        raise KeyError(f"unknown prompt {name!r}; known: {sorted(PROMPTS)}") from None


def reload_prompts() -> dict[str, PromptSpec]:
    """Reload packs from disk (tests / hot edit)."""
    global PROMPTS
    PROMPTS = load_prompts()
    return PROMPTS


def current_versions() -> dict[str, dict[str, str]]:
    return {n: {"version": p.version, "fingerprint": p.fingerprint} for n, p in sorted(PROMPTS.items())}


def version_problems() -> list[str]:
    """Prompts whose text or output model changed without a version bump (or are new / removed)."""
    stored = json.loads(VERSIONS_FILE.read_text(encoding="utf-8")) if VERSIONS_FILE.is_file() else {}
    now = current_versions()
    problems = [f"{n}: not recorded in {VERSIONS_FILE.name}" for n in now if n not in stored]
    problems += [f"{n}: recorded but no longer registered" for n in stored if n not in now]
    for n, cur in now.items():
        old = stored.get(n)
        if old and old["fingerprint"] != cur["fingerprint"] and old["version"] == cur["version"]:
            problems.append(f"{n}: template or output model changed but version is still {cur['version']}")
        elif old and old != cur:
            problems.append(f"{n}: version bumped to {cur['version']}; record it with --write")
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Check or record prompt versions from packs/*.md.")
    parser.add_argument("--write", action="store_true", help=f"record current versions in {VERSIONS_FILE.name}")
    parser.add_argument("--reload", action="store_true", help="reload packs from disk before checking")
    args = parser.parse_args(argv)
    if args.reload:
        reload_prompts()
    problems = version_problems()
    # Refuse --write while a template changed without a version bump (same gate as CI).
    bump_needed = [p for p in problems if "still " in p and "version is still" in p]
    if args.write:
        if bump_needed:
            print("prompt version problems:", file=sys.stderr)
            for p in bump_needed:
                print(f"  - {p}", file=sys.stderr)
            return 1
        VERSIONS_FILE.write_text(json.dumps(current_versions(), indent=2) + "\n", encoding="utf-8")
        print(f"wrote {VERSIONS_FILE}")
        return 0
    if problems:
        print("prompt version problems:", file=sys.stderr)
        for p in problems:
            print(f"  - {p}", file=sys.stderr)
        return 1
    print(f"ok: {len(PROMPTS)} prompts match {VERSIONS_FILE.name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
