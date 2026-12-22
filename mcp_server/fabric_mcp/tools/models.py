"""Inputs and outputs of the MCP tools (plan.md §10): the contract the API codes against.

The API keeps its own copies of the shapes it needs (no shared code); the JSON schemas of these models are
exported to the API's contract fixtures and a system test fails when the two drift.

Every output carries a ``status``. Expected outcomes (NOT_DOCUMENTED, validation failure, procedure not
available locally, query timeout) are statuses with a message the user may see, not errors; tool errors
are reserved for broken input and are reported without internal details.
"""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

Scalar = str | int | float | bool | None


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


# --------------------------------------------------------------------------- resolve_ontology


class ClarificationIn(_Model):
    term: str = Field(min_length=1, max_length=200)
    meaning: str = Field(min_length=1, max_length=500)


class ResolveOntologyOutput(_Model):
    status: Literal["ok", "not_documented"]
    not_documented: list[str] = Field(default_factory=list)
    context: dict[str, Any]  # GroundingContext as JSON (kept in workflow state, used for validation and the trace)
    context_yaml: str  # the same context as compact YAML, for prompts
    core_objects: list[str] = Field(default_factory=list)
    objects: list[str] = Field(default_factory=list)


# --------------------------------------------------------------------------- describe_object


class ObjectDescription(_Model):
    kind: Literal["entity", "view", "metric", "procedure", "condition_code", "column", "term"]
    name: str
    object: str | None = None  # schema-qualified table/view/procedure, when there is one
    definition: dict[str, Any]


class DescribeObjectOutput(_Model):
    status: Literal["ok", "not_documented"]
    query: str
    matches: list[ObjectDescription] = Field(default_factory=list)
    message: str | None = None


# --------------------------------------------------------------------------- validate_sql / execute_readonly_sql


class GroundingFlags(_Model):
    """What the question asked for, where it changes a validator lint (set by the workflow from grounding)."""

    history_requested: bool = False
    calendar_window_requested: bool = False
    agreement_price_requested: bool = False


class SqlIssue(_Model):
    code: str
    severity: Literal["error", "warning"]
    message: str


class ValidateSqlOutput(_Model):
    status: Literal["ok", "invalid"]
    errors: list[SqlIssue] = Field(default_factory=list)
    warnings: list[SqlIssue] = Field(default_factory=list)
    objects: list[str] = Field(default_factory=list)
    columns: list[str] = Field(default_factory=list)


QueryStatus = Literal["ok", "invalid", "unsupported_locally", "timeout", "error"]


class QueryOutput(_Model):
    status: QueryStatus
    columns: list[str] = Field(default_factory=list)
    rows: list[list[Scalar]] = Field(default_factory=list)  # JSON values: decimals as numbers, dates as ISO text
    row_count: int = 0
    truncated: bool = False
    row_cap: int | None = None
    sql: str | None = None  # the validated, row-capped T-SQL that was run
    as_of: str | None = None  # ISO date the query ran
    data_through: str | None = None  # latest date the data covers, when known (local: the mirror's claim end)
    data_mode: Literal["local_mirror", "fabric"]
    elapsed_ms: int | None = None
    errors: list[SqlIssue] = Field(default_factory=list)
    warnings: list[SqlIssue] = Field(default_factory=list)
    objects: list[str] = Field(default_factory=list)
    error: str | None = None  # user-safe message for status timeout / error / unsupported_locally


# --------------------------------------------------------------------------- execute_documented_procedure


class ResultSet(_Model):
    columns: list[str]
    rows: list[list[Scalar]]
    row_count: int
    truncated: bool = False


class ProcedureOutput(_Model):
    status: Literal["ok", "not_documented", "unavailable_locally", "invalid_parameters", "timeout", "error"]
    procedure: str
    result_sets: list[ResultSet] = Field(default_factory=list)
    missing: list[str] = Field(default_factory=list)  # documented parameters with no value
    unknown: list[str] = Field(default_factory=list)  # given parameters the signature does not have
    message: str | None = None
    data_mode: Literal["local_mirror", "fabric"]
    elapsed_ms: int | None = None


# --------------------------------------------------------------------------- reports


class ChartSpec(_Model):
    type: Literal["bar", "line", "pie", "none"] = "none"
    x: str | None = None
    y: list[str] = Field(default_factory=list)


class ReportSection(_Model):
    heading: str
    kind: Literal["text", "bullets", "table", "chart"]
    text: str | None = None
    bullets: list[str] = Field(default_factory=list)
    request_id: str | None = None
    chart: ChartSpec | None = None

    @model_validator(mode="after")
    def _payload(self) -> ReportSection:
        if self.kind in ("table", "chart") and not self.request_id:
            raise ValueError(f"{self.kind} sections need request_id")
        if self.kind == "chart" and (self.chart is None or self.chart.type == "none"):
            raise ValueError("chart sections need a chart spec")
        return self


class MethodEntry(_Model):
    request_id: str
    question: str
    objects: list[str] = Field(default_factory=list)
    formulas: list[str] = Field(default_factory=list)
    filters: list[str] = Field(default_factory=list)
    as_of: str | None = None
    data_mode: str | None = None


class ReportDocumentSpec(_Model):
    """The document plan written by the API's DOCUMENT_PLANNER_PROMPT (same shape as the API's model)."""

    title: str
    subtitle: str | None = None
    sections: list[ReportSection] = Field(min_length=1)
    definitions_and_method: list[MethodEntry] = Field(min_length=1)


class ReportResult(_Model):
    """A stored query result the report shows (the API keeps results; the server keeps nothing)."""

    request_id: str
    columns: list[str] = Field(min_length=1)
    rows: list[list[Scalar]]
    row_count: int | None = None  # rows the query returned, when more than ``rows`` were kept
    truncated: bool = False

    @model_validator(mode="after")
    def _shape(self) -> ReportResult:
        if any(len(r) != len(self.columns) for r in self.rows):
            raise ValueError(f"result {self.request_id}: every row needs {len(self.columns)} values")
        return self


class ReportFile(_Model):
    status: Literal["ok"] = "ok"
    format: Literal["pptx", "pdf"]
    file_name: str
    content_type: str
    size_bytes: int
    sha256: str
    pages: int  # slides or PDF pages
    content_base64: str


# --------------------------------------------------------------------------- ontology_status


class OntologyStatusOutput(_Model):
    """What the API's admin routes show about the ontology (``/admin/ontology/integrity``, deep health).
    Findings are short strings (check/code/subject and location), never data."""

    status: Literal["ok", "issues"]  # issues: unwaived findings or stale waivers
    ontology_name: str
    ontology_version: str
    data_mode: Literal["local_mirror", "fabric"]
    data_through: str | None = None
    findings: int
    waived: int
    unwaived: list[str] = Field(default_factory=list)
    stale_waivers: list[str] = Field(default_factory=list)
    index_mode: Literal["full", "vector", "keyword_only"]
    index_documents: int | None = None
