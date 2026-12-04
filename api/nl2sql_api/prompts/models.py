"""Structured outputs of every prompt (plan.md §7, §9.4). Every LLM call validates into one of these.

Models forbid unknown keys and check their own consistency (e.g. ``needs_clarification`` needs a question),
so a malformed answer fails validation and goes to the shared correction/retry path instead of being used.
Free-form dicts are avoided: they do not survive strict JSON-schema structured output.
"""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class _Out(BaseModel):
    model_config = ConfigDict(extra="forbid")


# --------------------------------------------------------------------------- 1. intent


Intent = Literal[
    "data_query",
    "procedure_call",
    "describe_object",
    "export_ppt",
    "export_pdf",
    "end_session",
    # Limited conversation follow-ups (Plan/nextphase_followups.md) — not open-ended chat.
    "explain_previous",
    "result_followup",
    "refine_previous",
    "help",
]

ExplainFocus = Literal["all", "filters", "objects", "formula", "sql", "time_window", "corrections"]


class IntentResult(_Out):
    """``describe_object`` (golden Q13 "What does ZBGP mean?") is answered from the ontology without SQL.

    Follow-up intents use ``target_ref`` (``T-1`` …) and optional ``focus`` / ``rewritten_question``.
    """

    intent: Intent
    export_formats: list[Literal["pptx", "pdf"]] = Field(default_factory=list)
    reason: str = ""
    target_ref: str | None = None
    confidence: float = Field(default=0.5, ge=0.0, le=1.0)
    focus: ExplainFocus | None = None
    rewritten_question: str | None = None

    @model_validator(mode="after")
    def _formats(self) -> IntentResult:
        implied = {"export_ppt": "pptx", "export_pdf": "pdf"}.get(self.intent)
        if implied and implied not in self.export_formats:
            self.export_formats = [implied, *self.export_formats]
        if not implied and self.export_formats:
            raise ValueError("export_formats is only allowed for export intents")
        return self


# --------------------------------------------------------------------------- 2. grounding


class BusinessTerm(_Out):
    term: str
    mapped_to: str
    confidence: float = Field(ge=0.0, le=1.0)


class GroundingResult(_Out):
    status: Literal["ok", "needs_clarification", "not_documented"]
    business_terms: list[BusinessTerm] = Field(default_factory=list)
    clarifying_question: str | None = None
    clarification_options: list[str] = Field(default_factory=list)
    not_documented_reason: str | None = None
    strategy: Literal["curated_view", "base_tables", "procedure"] | None = None
    objects: list[str] = Field(default_factory=list)
    metrics: list[str] = Field(default_factory=list)
    rules_applied: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _consistent(self) -> GroundingResult:
        if self.status == "needs_clarification" and not self.clarifying_question:
            raise ValueError("needs_clarification requires clarifying_question")
        if self.status == "not_documented" and not self.not_documented_reason:
            raise ValueError("not_documented requires not_documented_reason")
        if self.status == "ok" and (self.strategy is None or not self.objects):
            raise ValueError("ok requires a strategy and at least one object")
        return self


# --------------------------------------------------------------------------- 3./4. SQL


class SqlGeneration(_Out):
    sql: str = Field(min_length=1)
    objects_used: list[str] = Field(default_factory=list)
    metrics_used: list[str] = Field(default_factory=list)
    rules_applied: list[str] = Field(default_factory=list)
    assumptions: list[str] = Field(default_factory=list)


class SqlCorrection(SqlGeneration):
    changes: list[str] = Field(default_factory=list, description="what was changed and why, one item per fix")


# --------------------------------------------------------------------------- 5. procedure parameters


class ParameterValue(_Out):
    name: str
    value: str | None = None  # as stated by the user; typed and bound by the executor, never concatenated


class ProcedureParams(_Out):
    procedure: str
    parameters: list[ParameterValue] = Field(default_factory=list)
    missing: list[str] = Field(default_factory=list)
    clarifying_question: str | None = None

    @model_validator(mode="after")
    def _ask_when_missing(self) -> ProcedureParams:
        if self.missing and not self.clarifying_question:
            raise ValueError("missing parameters require clarifying_question")
        return self


# --------------------------------------------------------------------------- 6. answer + grounding trace


class GroundingTrace(_Out):
    """Built by code from the executed state (never by the LLM), shown under every data answer."""

    objects: list[str] = Field(default_factory=list)
    metrics: list[str] = Field(default_factory=list)
    formulas: list[str] = Field(default_factory=list)
    filters: list[str] = Field(default_factory=list)
    joins: list[str] = Field(default_factory=list)
    as_of: str | None = None
    row_count: int | None = None
    truncated: bool = False
    data_mode: Literal["local_mirror", "fabric"] | None = None
    sql: str | None = None
    caveats: list[str] = Field(default_factory=list)


class AnswerSynthesis(_Out):
    answer: str = Field(min_length=1, description="business summary in markdown, numbers only from the result")
    highlights: list[str] = Field(default_factory=list)
    caveats: list[str] = Field(default_factory=list)
    follow_ups: list[str] = Field(default_factory=list, max_length=3)


# --------------------------------------------------------------------------- 7. documents


class ChartSpec(_Out):
    type: Literal["bar", "line", "pie", "none"] = "none"
    x: str | None = None
    y: list[str] = Field(default_factory=list)


class ReportSection(_Out):
    heading: str
    kind: Literal["text", "bullets", "table", "chart"]
    text: str | None = None
    bullets: list[str] = Field(default_factory=list)
    request_id: str | None = None  # table/chart sections point at a stored result, never at inline rows
    chart: ChartSpec | None = None

    @model_validator(mode="after")
    def _payload(self) -> ReportSection:
        if self.kind in ("table", "chart") and not self.request_id:
            raise ValueError(f"{self.kind} sections need request_id")
        if self.kind == "chart" and (self.chart is None or self.chart.type == "none"):
            raise ValueError("chart sections need a chart spec")
        return self


class MethodEntry(_Out):
    request_id: str
    question: str
    objects: list[str] = Field(default_factory=list)
    formulas: list[str] = Field(default_factory=list)
    filters: list[str] = Field(default_factory=list)
    as_of: str | None = None
    data_mode: str | None = None


class ReportDocumentSpec(_Out):
    title: str
    subtitle: str | None = None
    sections: list[ReportSection] = Field(min_length=1)
    definitions_and_method: list[MethodEntry] = Field(min_length=1)


# --------------------------------------------------------------------------- 8. session summary


class NotDocumentedRequest(_Out):
    request: str
    reason: str


class Clarification(_Out):
    term: str
    meaning: str


class SessionSummaryOutput(_Out):
    """SUM-30: every required section is present (possibly empty)."""

    summary_text: str = Field(min_length=1)
    questions: list[str]
    objects_used: list[str]
    metrics: list[str]
    key_findings: list[str]
    files: list[str]
    not_documented_requests: list[NotDocumentedRequest]
    clarifications: list[Clarification]
    queries_run: list[str] = Field(default_factory=list, description="short labels of SQL/procedures run")


# --------------------------------------------------------------------------- 9. context compaction


class KeyNumber(_Out):
    label: str
    value: str
    as_of: str | None = None


class ContextCompactionOutput(_Out):
    """Rolling summary of the turns being dropped (plan.md §9.4)."""

    running_summary: str = Field(min_length=1)
    questions: list[str]
    objects_used: list[str]
    filters: list[str]
    clarifications: list[Clarification]
    key_numbers: list[KeyNumber]
    files: list[str]
    open_threads: list[str]
