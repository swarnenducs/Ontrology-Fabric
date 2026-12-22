"""The workflow's only door to the MCP server (ontology, SQL, Gold data, reports; plan.md §10).

The API shares no code with the MCP server, so it keeps its own reading of the tool outputs here. The models
ignore fields they do not know (a newer server may add some); the fields they declare are checked against
the server's published schemas by ``tests/contract`` (fixtures exported by the MCP project).

``McpGateway`` is the interface the nodes use. ``HttpMcpGateway`` calls the server over streamable HTTP with
a bearer token in azure (Entra, scope ``MCP_AUTH_SCOPE``); tests use a scripted fake with the same methods.
"""
from __future__ import annotations

import asyncio
import concurrent.futures
import logging
from typing import TYPE_CHECKING, Any, Callable, Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field

if TYPE_CHECKING:
    from nl2sql_api.config import Settings

log = logging.getLogger(__name__)

Scalar = str | int | float | bool | None


class _In(BaseModel):
    model_config = ConfigDict(extra="ignore")


class ResolveOut(_In):
    status: Literal["ok", "not_documented"]
    not_documented: list[str] = Field(default_factory=list)
    context: dict[str, Any] = Field(default_factory=dict)
    context_yaml: str = ""
    core_objects: list[str] = Field(default_factory=list)
    objects: list[str] = Field(default_factory=list)


class DescribeMatch(_In):
    kind: str
    name: str
    object: str | None = None
    definition: dict[str, Any] = Field(default_factory=dict)


class DescribeOut(_In):
    status: Literal["ok", "not_documented"]
    query: str
    matches: list[DescribeMatch] = Field(default_factory=list)
    message: str | None = None


class SqlIssue(_In):
    code: str
    severity: str
    message: str


class ValidateOut(_In):
    status: Literal["ok", "invalid"]
    errors: list[SqlIssue] = Field(default_factory=list)
    warnings: list[SqlIssue] = Field(default_factory=list)
    objects: list[str] = Field(default_factory=list)


class QueryOut(_In):
    status: Literal["ok", "invalid", "unsupported_locally", "timeout", "error"]
    columns: list[str] = Field(default_factory=list)
    rows: list[list[Scalar]] = Field(default_factory=list)
    row_count: int = 0
    truncated: bool = False
    row_cap: int | None = None
    sql: str | None = None
    as_of: str | None = None
    data_through: str | None = None
    data_mode: Literal["local_mirror", "fabric"]
    errors: list[SqlIssue] = Field(default_factory=list)
    warnings: list[SqlIssue] = Field(default_factory=list)
    objects: list[str] = Field(default_factory=list)
    error: str | None = None


class ResultSetOut(_In):
    columns: list[str]
    rows: list[list[Scalar]]
    row_count: int
    truncated: bool = False


class ProcedureOut(_In):
    status: Literal["ok", "not_documented", "unavailable_locally", "invalid_parameters", "timeout", "error"]
    procedure: str
    result_sets: list[ResultSetOut] = Field(default_factory=list)
    missing: list[str] = Field(default_factory=list)
    unknown: list[str] = Field(default_factory=list)
    message: str | None = None
    data_mode: Literal["local_mirror", "fabric"]


class ReportFileOut(_In):
    format: Literal["pptx", "pdf"]
    file_name: str
    content_type: str
    size_bytes: int
    sha256: str
    pages: int
    content_base64: str


class OntologyStatusOut(_In):
    """``ontology_status``: for the admin routes and readiness (not used by the workflow)."""

    status: Literal["ok", "issues"]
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


class McpError(RuntimeError):
    """The MCP server could not be reached or refused the call. The message is safe to show."""


class McpGateway(Protocol):
    def resolve_ontology(self, question: str, clarifications: list[dict[str, str]]) -> ResolveOut: ...
    def describe_object(self, name: str) -> DescribeOut: ...
    def validate_sql(self, sql: str, grounding: dict[str, bool]) -> ValidateOut: ...
    def execute_readonly_sql(self, sql: str, grounding: dict[str, bool]) -> QueryOut: ...
    def execute_documented_procedure(self, procedure: str, params: dict[str, Any]) -> ProcedureOut: ...
    def generate_report(self, fmt: Literal["pptx", "pdf"], spec: dict[str, Any],
                        results: list[dict[str, Any]]) -> ReportFileOut: ...
    def ontology_snapshot(self, secret: str) -> dict: ...
    def replace_ontology(self, markdown: str, secret: str, revision: str, progress=None) -> dict: ...
    def ontology_status(self) -> OntologyStatusOut: ...


REPORT_TOOLS = {"pptx": "generate_ppt_report", "pdf": "generate_pdf_report"}


def _run_sync(coro):
    """Run a coroutine from sync code, also when called inside a running event loop (FastAPI)."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(asyncio.run, coro).result()


class HttpMcpGateway:
    """Calls the MCP tools. ``target`` is the server URL (or, in tests, an in-process server object)."""

    def __init__(self, target: Any, *, timeout_s: float = 120.0,
                 token_provider: Callable[[], str] | None = None) -> None:
        self.target = target
        self.timeout_s = timeout_s
        self.token_provider = token_provider

    async def _call(self, tool: str, args: dict[str, Any], progress=None) -> dict[str, Any]:
        from fastmcp import Client

        auth = self.token_provider() if self.token_provider else None
        try:
            async with Client(self.target, auth=auth, timeout=self.timeout_s) as client:
                async def notify(done, total, message):
                    if message:
                        progress(message)

                options = {"progress_handler": notify} if progress else {}
                result = await client.call_tool(tool, args, raise_on_error=False, **options)
        except Exception as exc:  # connection refused, TLS, 401, timeout
            log.warning("MCP call %s failed: %s", tool, type(exc).__name__)
            raise McpError("The data service is not reachable right now.") from exc
        if result.is_error:
            text = " ".join(getattr(c, "text", "") for c in (result.content or [])).strip()
            raise McpError(text or f"The data service rejected the {tool} call.")
        if not isinstance(result.structured_content, dict):
            raise McpError(f"The data service returned no structured result for {tool}.")
        return result.structured_content

    def _tool(self, tool: str, args: dict[str, Any]) -> dict[str, Any]:
        return _run_sync(self._call(tool, args))

    def resolve_ontology(self, question: str, clarifications: list[dict[str, str]]) -> ResolveOut:
        return ResolveOut.model_validate(self._tool("resolve_ontology",
                                                    {"question": question, "clarifications": clarifications}))

    def describe_object(self, name: str) -> DescribeOut:
        return DescribeOut.model_validate(self._tool("describe_object", {"name": name}))

    def validate_sql(self, sql: str, grounding: dict[str, bool]) -> ValidateOut:
        return ValidateOut.model_validate(self._tool("validate_sql", {"sql": sql, "grounding": grounding}))

    def execute_readonly_sql(self, sql: str, grounding: dict[str, bool]) -> QueryOut:
        return QueryOut.model_validate(self._tool("execute_readonly_sql", {"sql": sql, "grounding": grounding}))

    def execute_documented_procedure(self, procedure: str, params: dict[str, Any]) -> ProcedureOut:
        return ProcedureOut.model_validate(self._tool("execute_documented_procedure",
                                                      {"procedure": procedure, "params": params}))

    def generate_report(self, fmt: Literal["pptx", "pdf"], spec: dict[str, Any],
                        results: list[dict[str, Any]]) -> ReportFileOut:
        return ReportFileOut.model_validate(self._tool(REPORT_TOOLS[fmt], {"spec": spec, "results": results}))

    def replace_ontology(self, markdown: str, secret: str, revision: str, progress=None) -> dict:
        args = {"markdown": markdown, "secret": secret, "revision": revision}
        return _run_sync(self._call("replace_ontology", args, progress))

    def ontology_snapshot(self, secret: str) -> dict:
        return self._tool("ontology_snapshot", {"secret": secret})

    def ontology_status(self) -> OntologyStatusOut:
        return OntologyStatusOut.model_validate(self._tool("ontology_status", {}))


def entra_token_provider(settings: Settings) -> Callable[[], str]:
    """azure: a fresh Entra access token for the MCP server's scope (cached and refreshed by azure-identity)."""
    from nl2sql_api.db.context_engine import context_credential

    credential = context_credential(settings)
    scope = settings.MCP_AUTH_SCOPE or ""
    return lambda: credential.get_token(scope).token


def gateway_from_settings(settings: Settings) -> HttpMcpGateway:
    provider = entra_token_provider(settings) if settings.is_azure else None
    return HttpMcpGateway(settings.MCP_SERVER_URL, timeout_s=settings.MCP_TIMEOUT_S, token_provider=provider)
