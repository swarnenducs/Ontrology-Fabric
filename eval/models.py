"""Load ``golden_questions.yml`` into typed models."""
from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator

EVAL_ROOT = Path(__file__).resolve().parent
DEFAULT_SUITE = EVAL_ROOT / "golden_questions.yml"


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Targets(_Strict):
    NL_01: float = Field(alias="NL-01")
    NL_02: float = Field(alias="NL-02")
    NL_03: float = Field(alias="NL-03")
    NL_04: dict[str, float] = Field(alias="NL-04")
    NL_05: dict[str, float] = Field(alias="NL-05")
    NL_06: int = Field(alias="NL-06")


class Question(_Strict):
    id: str
    question: str
    expected_status: str | list[str]
    expected_intent: str | None = None
    expected_objects: dict[str, dict[str, list[str]]] = Field(default_factory=dict)
    expected_filters: list[str] = Field(default_factory=list)
    expected_columns_any: list[str] = Field(default_factory=list)
    expected_formats: list[str] = Field(default_factory=list)
    reference_sql: str | None = None
    match_on: list[str] = Field(default_factory=list)
    match_keys: list[str] = Field(default_factory=list)  # subset of match_on used as join keys for NL-03
    # Optional aliases for NL-03 when the model renames columns (e.g. AGREEMENT_NUM → agreement_number).
    match_aliases: dict[str, list[str]] = Field(default_factory=dict)
    should_clarify: bool = False
    clarification_options_any: list[str] = Field(default_factory=list)
    should_not_documented: bool = False
    documented_gap: bool = False
    runs_sql: bool = False
    setup_questions: list[str] = Field(default_factory=list)
    answer_must_contain: list[str] = Field(default_factory=list)
    report_must_include: list[str] = Field(default_factory=list)
    notes: str | None = None

    @field_validator("expected_status", mode="before")
    @classmethod
    def _status_list(cls, v: Any) -> Any:
        return v

    def status_ok(self, status: str) -> bool:
        wanted = self.expected_status if isinstance(self.expected_status, list) else [self.expected_status]
        return status in wanted

    def objects_for(self, app_env: str, overlay_state: str) -> list[str]:
        by_env = self.expected_objects.get(app_env) or self.expected_objects.get("local") or {}
        if overlay_state in by_env:
            return list(by_env[overlay_state])
        if "no_overlays" in by_env:
            return list(by_env["no_overlays"])
        return []


class EvalSuite(_Strict):
    version: int
    targets: Targets
    questions: list[Question]

    def by_id(self, qid: str) -> Question:
        for q in self.questions:
            if q.id == qid:
                return q
        raise KeyError(qid)


def load_suite(path: Path | None = None) -> EvalSuite:
    path = path or DEFAULT_SUITE
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    return EvalSuite.model_validate(data)
