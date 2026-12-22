"""Request and response bodies of the REST API, and the Server-Sent Events of a chat turn (API-03).

A turn streams ``progress*`` and then exactly one of ``answer`` / ``clarification`` / ``not_documented`` /
``error``, then ``done``. Every event's ``data`` is one JSON object that validates against the model below.
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

RequestId = str  # request ids are generated server-side unless the client supplies a safe one
_ID = r"^[A-Za-z0-9_-]{1,64}$"


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid")


class _Out(BaseModel):
    model_config = ConfigDict(extra="forbid")


def _stripped(v: Any) -> Any:
    return v.strip() if isinstance(v, str) else v


# ------------------------------------------------------------------------------------ auth
class DevTokenIn(_In):
    user_id: str = Field(pattern=r"^[A-Za-z0-9_.@-]{1,128}$")
    roles: list[Literal["Admin"]] = Field(default_factory=list)
    ttl_s: int = Field(3600, ge=60, le=86_400)


class DevTokenOut(_Out):
    access_token: str
    token_type: Literal["Bearer"] = "Bearer"
    expires_in: int


# ------------------------------------------------------------------------------------ me
class OntologyUploadIn(_In):
    filename: str = Field(min_length=4, max_length=255, pattern=r"(?i)\.(md|ya?ml)$")
    markdown: str = Field(min_length=1, max_length=1048576)


class OntologyVersionOut(_Out):
    id: int
    filename: str
    version: str | None
    documents: int | None
    uploaded_by: str
    created_at: datetime
    status: str
    active: bool


class OntologyUploadOut(_Out):
    id: int
    status: Literal["updated", "cleanup_pending"]
    version: str
    documents: int


class Features(_Out):
    ontology_upload: bool
    procedures_available: bool  # documented stored procedures run only against Fabric (azure)
    exports: list[str]
    data_mode: Literal["local_mirror", "fabric"]


class MeOut(_Out):
    user_id: str
    roles: list[str]
    environment: Literal["local", "azure"]
    features: Features


# ------------------------------------------------------------------------------------ sessions
class SessionCreateIn(_In):
    title: str | None = Field(None, max_length=200)

    _strip = field_validator("title", mode="before")(_stripped)


class SessionOut(_Out):
    session_id: str
    title: str | None
    created_at: datetime
    last_activity_at: datetime
    turns: int
    summary_label: Literal["final", "provisional", "pending", "none"]
    summary_text: str | None


class SessionPage(_Out):
    items: list[SessionOut]
    page: int
    page_size: int
    has_more: bool


class FileOut(_Out):
    file_id: str
    format: Literal["pptx", "pdf"]
    request_ids: list[str] = Field(default_factory=list)
    file_name: str | None = None
    size_bytes: int | None = None
    pages: int | None = None
    created_at: datetime | None = None
    download_url: str


class SessionDetail(SessionOut):
    objects_used: list[str]
    files: list[FileOut]
    summary_status: Literal["pending", "done", "failed"] | None
    summary_covered_through: str | None
    last_snapshot_at: datetime | None


class ConfidenceFields(_Out):
    confidence_score: int | None = Field(None, ge=0, le=100, description="Validation evidence points, not a probability")
    confidence_level: Literal["high", "moderate", "low"] | None = None
    confidence_breakdown: dict[str, int] | None = None
    confidence_notes: list[str] | None = None


class AnswerPayload(ConfidenceFields):
    """Typed chat envelope (§5.6). UI clients render ``blocks`` in order; they never reformat ``d``."""

    model_config = ConfigDict(extra="allow")

    payload_version: Literal["1.0"] = "1.0"
    status: Literal["answer", "clarification", "not_documented", "error", "unavailable"]
    request_id: str
    as_of: str | None = None
    blocks: list[dict[str, Any]] = Field(default_factory=list)
    grounding_trace: dict[str, Any] | None = None
    files: list[dict[str, Any]] = Field(default_factory=list)


class MessageOut(_Out):
    id: str | None
    role: Literal["user", "assistant"]
    text: str
    request_id: str | None
    payload: AnswerPayload | None = None  # Resume: same envelope as the live SSE turn


class PendingQuestion(_Out):
    model_config = ConfigDict(extra="allow")

    kind: str | None = None
    question: str | None = None
    options: list[str] = Field(default_factory=list)
    request_id: str | None = None


class MessagesOut(_Out):
    messages: list[MessageOut]
    running_summary: str | None
    pending: PendingQuestion | None


class ContextOut(_Out):
    context_tokens: int
    budget_tokens: int
    compact_at_tokens: int
    compaction_count: int
    compaction_failed: bool
    last_snapshot_at: datetime | None


class SummaryOut(_Out):
    session_id: str
    status: Literal["pending", "done", "failed", "empty"]  # empty: a session with no turns gets no summary
    summary_text: str | None = None
    covered_through_request_id: str | None = None
    trigger: str | None = None
    attempts: int = 0


# ------------------------------------------------------------------------------------ turns
class StopOut(_Out):
    stopped: bool  # false when no answer was running on this session


class MessageIn(_In):
    text: str = Field(min_length=1, max_length=4000)
    request_id: str | None = Field(None, pattern=_ID)

    _strip = field_validator("text", mode="before")(_stripped)


class ResumeIn(_In):
    answer: str = Field(min_length=1, max_length=2000)

    _strip = field_validator("answer", mode="before")(_stripped)


class ExportIn(_In):
    format: Literal["pptx", "pdf"]
    request_ids: list[str] | None = Field(None, min_length=1, max_length=20)

    @field_validator("request_ids")
    @classmethod
    def _ids(cls, v: list[str] | None) -> list[str] | None:
        import re

        if v is not None and not all(re.match(_ID, x) for x in v):
            raise ValueError("request ids must match " + _ID)
        return v


class ExportOut(_Out):
    request_id: str
    message: str | None
    files: list[FileOut]


class ColumnMeta(_Out):
    key: str
    label: str
    value_type: Literal["integer", "decimal", "float", "string", "date", "boolean"] = "string"
    semantic_type: str = "text"
    unit: str | None = None
    currency: str | None = None
    precision: int | None = None
    scale: str | int | None = None
    code_meaning: str | None = None


class ResultOut(_Out):
    """The stored rows of one answer (the full result is capped by the MCP server; ``shown`` <= ``limit``)."""

    request_id: str
    columns: list[str]
    column_meta: list[ColumnMeta] = Field(default_factory=list)
    rows: list[list[Any]]
    row_count: int
    truncated: bool  # the query hit the server's row cap
    shown: int
    page: int = 1
    page_size: int | None = None
    next_page_url: str | None = None
    download_urls: dict[str, str] | None = None
    sql: str | None
    as_of: str | None
    data_through: str | None
    data_mode: Literal["local_mirror", "fabric"] | None


class FeedbackIn(_In):
    request_id: str = Field(pattern=_ID)
    rating: Literal[1, -1]
    comment: str | None = Field(None, max_length=2000)


class FeedbackOut(_Out):
    request_id: str
    rating: int
    comment: str | None


class CallLogEntry(_Out):
    """One underlying LLM or MCP call for a turn (no prompt/result bodies)."""

    seq: int
    kind: Literal["llm", "mcp"]
    name: str
    duration_ms: int
    status: Literal["ok", "error"] = "ok"
    error: str | None = None


class RequestApiLogEntry(_Out):
    """One endpoint under a turn's application log JSON (``api[]``)."""

    endpoint: str
    logs: dict[str, Any] = Field(default_factory=dict)


class TurnOut(_Out):
    """One logged turn with its underlying call inventory (GET /turns/{request_id})."""

    request_id: str
    question: str
    answer: str | None = None
    intent: str | None = None
    status: str | None = None
    latency_ms: int | None = None
    calls: list[CallLogEntry] = Field(default_factory=list)
    # Preferred JSON shape for the UI "Request logs" tab: {request_id, api:[{endpoint, logs}]}
    api: list[RequestApiLogEntry] = Field(default_factory=list)
    log: dict[str, Any] = Field(default_factory=dict)


# ------------------------------------------------------------------------------------ SSE events
class ProgressEvent(_Out):
    step: str
    label: str


class ClarificationEvent(_Out):
    request_id: str
    question: PendingQuestion
    payload: AnswerPayload | None = None
    calls: list[CallLogEntry] = Field(default_factory=list)
    api: list[RequestApiLogEntry] = Field(default_factory=list)
    log: dict[str, Any] | None = None


class AnswerEvent(ConfidenceFields):
    request_id: str
    status: Literal["answered", "exported", "summarized"]
    answer: str | None
    # Typed envelope (preferred). ``answer`` / ``trace`` / ``files`` stay for older clients.
    payload_version: Literal["1.0"] | None = None
    blocks: list[dict[str, Any]] | None = None
    as_of: str | None = None
    payload: AnswerPayload | None = None
    trace: dict[str, Any] | None = None
    files: list[FileOut] = Field(default_factory=list)
    calls: list[CallLogEntry] = Field(default_factory=list)
    api: list[RequestApiLogEntry] = Field(default_factory=list)
    log: dict[str, Any] | None = None


class NotDocumentedEvent(_Out):
    request_id: str
    message: str | None
    payload: AnswerPayload | None = None
    calls: list[CallLogEntry] = Field(default_factory=list)
    api: list[RequestApiLogEntry] = Field(default_factory=list)
    log: dict[str, Any] | None = None


class ErrorEvent(_Out):
    code: str
    message: str
    request_id: str | None
    payload: AnswerPayload | None = None
    calls: list[CallLogEntry] = Field(default_factory=list)
    api: list[RequestApiLogEntry] = Field(default_factory=list)
    log: dict[str, Any] | None = None


class DoneEvent(_Out):
    request_id: str | None
    status: str
    context_tokens: int | None = None


EVENT_MODELS: dict[str, type[BaseModel]] = {
    "progress": ProgressEvent, "clarification": ClarificationEvent, "answer": AnswerEvent,
    "not_documented": NotDocumentedEvent, "error": ErrorEvent, "done": DoneEvent,
}


# ------------------------------------------------------------------------------------ admin
class OntologyOut(_Out):
    status: Literal["ok", "issues"]
    ontology_name: str
    ontology_version: str
    data_mode: Literal["local_mirror", "fabric"]
    data_through: str | None
    findings: int
    waived: int
    unwaived: list[str]
    stale_waivers: list[str]
    index_mode: Literal["full", "vector", "keyword_only"]
    index_documents: int | None


class ConfigOut(_Out):
    environment: Literal["local", "azure"]
    api_version: str
    settings: dict[str, Any]
    prompt_versions: dict[str, str]
    ontology: OntologyOut | None


class BacklogOut(_Out):
    id: int
    session_id: str
    requested_concept: str
    reason: str | None
    suggested_object: str | None
    status: Literal["open", "accepted", "rejected", "done"]
    triage_note: str | None
    triaged_by: str | None
    created_at: datetime
    updated_at: datetime | None


class BacklogPatchIn(_In):
    status: Literal["open", "accepted", "rejected", "done"]
    note: str | None = Field(None, max_length=2000)


class AdminFeedbackOut(_Out):
    id: int
    user_id: str
    session_id: str
    request_id: str
    rating: int
    comment: str | None
    created_at: datetime


class AdminSessionOut(_Out):
    session_id: str
    user_id: str
    title: str | None
    created_at: datetime
    last_activity_at: datetime
    deleted_at: datetime | None
    turns: int
    summary_status: str | None
    summary_text: str | None


class RetryOut(_Out):
    submitted: list[str]


class PurgeOut(_Out):
    sessions: int
    checkpoint_threads: int
    snapshots: int
    result_dirs: int
    retention_days: int


class ReindexOut(_Out):
    status: Literal["current", "rebuild_required"]
    index_mode: Literal["full", "vector", "keyword_only"]
    index_documents: int | None
    action: str | None


class EvalOut(_Out):
    metrics: dict[str, Any]


class StatusOut(_Out):
    status: str
