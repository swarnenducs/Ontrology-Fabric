"""The FastMCP server (plan.md §10): the seven tools the API's workflow calls, plus ``ontology_status`` for the
API's admin routes.

    python -m fabric_mcp.server          # streamable HTTP at http://MCP_HOST:MCP_PORT/MCP_PATH

Read-only tools (replace_ontology is separately enabled for administrators):
  resolve_ontology, describe_object, validate_sql, execute_readonly_sql, execute_documented_procedure,
  generate_ppt_report, generate_pdf_report, ontology_status

Expected outcomes come back as a ``status`` in the result. Tool errors are only for broken input; any
unexpected exception is reported as a generic error (``mask_error_details``) and logged here.

Auth: locally the server binds to loopback only and has no auth (config enforces it). In azure every call
needs an Entra access token issued for ``MCP_AUTH_AUDIENCE`` by ``MCP_AUTH_TENANT_ID`` to one of
``MCP_ALLOWED_CLIENT_IDS`` (the API's identity).
"""
from __future__ import annotations

from contextlib import nullcontext
import hmac
import json
import logging
import time
from datetime import date
from typing import Annotated, Any

import anyio
from fastmcp import Context, FastMCP
from fastmcp.exceptions import ToolError
from fastmcp.server.auth import AccessToken
from fastmcp.server.auth.providers.jwt import JWTVerifier
from mcp.types import ToolAnnotations
from pydantic import Field

from fabric_mcp.config import Settings
from fabric_mcp.ontology.loader import Ontology
from fabric_mcp.ontology.retriever import Retriever
from fabric_mcp.reports.common import ReportInputError
from fabric_mcp.reports.pdf_report import build_pdf
from fabric_mcp.reports.pptx_report import build_pptx
from fabric_mcp.sql.dialect import LocalUnsupportedError
from fabric_mcp.sql.executor import QueryError, QueryTimeoutError, SqlValidationError, execute_readonly
from fabric_mcp.sql.validator import ValidationContext
from fabric_mcp.sql.validator import validate_sql as run_validation
from fabric_mcp.tools.describe import describe_object as _describe
from fabric_mcp.tools.models import (
    ClarificationIn,
    DescribeObjectOutput,
    GroundingFlags,
    OntologyStatusOutput,
    ProcedureOutput,
    QueryOutput,
    ReportDocumentSpec,
    ReportFile,
    ReportResult,
    ResolveOntologyOutput,
    SqlIssue,
    ValidateSqlOutput,
)
from fabric_mcp.tools.procedures import execute_documented_procedure as _run_procedure
from fabric_mcp.tools.values import json_rows

log = logging.getLogger("fabric_mcp")

SERVER_NAME = "FabricGoldNL2SQL"
INSTRUCTIONS = (
    "Tools over the documented Fabric Gold layer ontology. Ground a question with resolve_ontology, validate "
    "generated T-SQL with validate_sql, run it with execute_readonly_sql (it validates again), and build reports "
    "from stored results. Anything the ontology does not document is NOT_DOCUMENTED."
)
READ_ONLY = ToolAnnotations(read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=False)

Sql = Annotated[str, Field(min_length=1, max_length=50_000, description="One T-SQL SELECT statement")]


class EntraCallerVerifier(JWTVerifier):
    """Entra RS256 token for this server's audience, from one of the allowed client applications."""

    def __init__(self, *, allowed_client_ids: list[str], **kwargs: Any) -> None:
        super().__init__(algorithm="RS256", **kwargs)
        self.allowed_client_ids = frozenset(allowed_client_ids)

    async def verify_token(self, token: str) -> AccessToken | None:
        access = await super().verify_token(token)
        if access is None:
            return None
        caller = (access.claims or {}).get("azp") or (access.claims or {}).get("appid")
        if caller not in self.allowed_client_ids:
            log.warning("rejected token from client %r (not in MCP_ALLOWED_CLIENT_IDS)", caller)
            return None
        return access


def entra_verifier(settings: Settings) -> EntraCallerVerifier:
    tenant = settings.MCP_AUTH_TENANT_ID
    return EntraCallerVerifier(
        jwks_uri=f"https://login.microsoftonline.com/{tenant}/discovery/v2.0/keys",
        issuer=f"https://login.microsoftonline.com/{tenant}/v2.0",
        audience=settings.MCP_AUTH_AUDIENCE,
        allowed_client_ids=settings.MCP_ALLOWED_CLIENT_IDS,
        ssrf_safe=True,
    )


def _issues(issues) -> list[SqlIssue]:
    return [SqlIssue(**i.as_dict()) for i in issues]


def _data_through(settings: Settings) -> str | None:
    """Local: the mirror's latest claim date (from its meta file). Azure: not known to the server yet."""
    if not settings.is_local:
        return None
    meta = settings.resolve(settings.GOLD_DB_PATH).with_suffix(".meta.json")
    try:
        return json.loads(meta.read_text(encoding="utf-8")).get("claims_end")
    except (OSError, ValueError):
        return None


def create_server(settings: Settings, *, onto: Ontology, retriever: Retriever, engine=None, auth=..., store=None) -> FastMCP:
    """Build the server. ``engine`` replaces the Gold engine (tests); ``auth`` overrides the verifier
    (default: none locally, Entra in azure)."""
    if auth is ...:
        auth = entra_verifier(settings) if settings.auth_required else None
    mcp = FastMCP(SERVER_NAME, instructions=INSTRUCTIONS, auth=auth, mask_error_details=True,
                  strict_input_validation=True)
    mode = settings.data_mode
    data_through = _data_through(settings)

    readers = store.readers if store else nullcontext()

    def current_ontology():
        return store.current.onto if store else onto

    if store and settings.MCP_UPLOAD_SECRET:
        def authorize_upload(secret: str) -> None:
            expected = settings.MCP_UPLOAD_SECRET.get_secret_value()
            if not hmac.compare_digest(secret.encode(), expected.encode()):
                raise ToolError("Upload authorization failed")

        @mcp.tool(annotations=READ_ONLY)
        def ontology_snapshot(secret: str) -> dict:
            """Admin only. Identify the active revision and export legacy YAML for SQL archival."""
            authorize_upload(secret)
            return store.snapshot()

        @mcp.tool(annotations=ToolAnnotations(read_only_hint=False, destructive_hint=True))
        async def replace_ontology(ctx: Context, markdown: Annotated[str, Field(min_length=1, max_length=1048576)], secret: str,
                             revision: Annotated[str, Field(pattern=r"^[0-9a-f]{32}$")]) -> dict:
            """Admin only. Validate and replace the complete ontology and its embeddings."""
            authorize_upload(secret)
            stages = ("validation", "document" if store.full else "embedding", "indexing", "verification", "activation", "cleanup")

            def report(stage):
                try:
                    anyio.from_thread.run(ctx.report_progress, stages.index(stage), len(stages), stage)
                except Exception:
                    log.warning("Could not send ontology progress notification")

            return await anyio.to_thread.run_sync(store.replace, markdown, revision, report)

    def logged(tool: str, started: float, **fields: Any) -> None:
        log.info("tool %s %s (%d ms)", tool, " ".join(f"{k}={v}" for k, v in fields.items()),
                 (time.monotonic() - started) * 1000)

    @mcp.tool(annotations=READ_ONLY)
    def resolve_ontology(
        question: Annotated[str, Field(min_length=1, max_length=4000)],
        clarifications: list[ClarificationIn] | None = None,
    ) -> ResolveOntologyOutput:
        """Ground a business question in the ontology: pinned terms, entities with columns, the documented
        join plan, metrics, views, procedures, rules, ambiguities, and NOT_DOCUMENTED findings.
        ``clarifications`` are earlier answers to clarifying questions ({term, meaning})."""
        started = time.monotonic()
        with readers:
            active = store.current if store else retriever
            ctx = active.retrieve(question, [c.model_dump() for c in clarifications or []])
        logged("resolve_ontology", started, status=ctx.status, objects=len(ctx.objects))
        return ResolveOntologyOutput(status=ctx.status, not_documented=ctx.not_documented,
                                     context=ctx.model_dump(mode="json"), context_yaml=ctx.to_prompt_yaml(),
                                     core_objects=sorted(ctx.core_objects), objects=sorted(ctx.objects))

    @mcp.tool(annotations=READ_ONLY)
    def describe_object(name: Annotated[str, Field(min_length=1, max_length=200)]) -> DescribeObjectOutput:
        """What the ontology documents about a name: condition code, entity, table, view, procedure, metric,
        column or business term. Answered from the ontology only; unknown names are NOT_DOCUMENTED."""
        started = time.monotonic()
        out = _describe(current_ontology(), name)
        logged("describe_object", started, status=out.status, matches=len(out.matches))
        return out

    @mcp.tool(annotations=READ_ONLY)
    def validate_sql(sql: Sql, grounding: GroundingFlags | None = None) -> ValidateSqlOutput:
        """Check generated T-SQL without running it: read-only single SELECT, documented objects and columns
        only, row cap, and the ontology's semantic rules. Errors block execution; warnings do not."""
        started = time.monotonic()
        res = run_validation(sql, current_ontology(), ValidationContext(**(grounding or GroundingFlags()).model_dump()))
        logged("validate_sql", started, ok=res.ok, errors=",".join(res.codes("error")) or "-")
        d = res.as_dict()
        return ValidateSqlOutput(status="ok" if res.ok else "invalid", errors=_issues(res.errors),
                                 warnings=_issues(res.warnings), objects=d["objects"], columns=d["columns"])

    @mcp.tool(annotations=READ_ONLY)
    def execute_readonly_sql(sql: Sql, grounding: GroundingFlags | None = None) -> QueryOutput:
        """Validate again (defence in depth), cap the rows, translate to SQLite on the local mirror, run
        read-only and return columns and rows. ``error`` carries the database message for the correction
        loop; it is for the caller, not for end users."""
        started = time.monotonic()
        snapshot = current_ontology()
        ctx = ValidationContext(**(grounding or GroundingFlags()).model_dump())
        base = {"data_mode": mode, "as_of": date.today().isoformat(), "data_through": data_through}
        try:
            r = execute_readonly(sql, settings=settings, onto=snapshot, ctx=ctx, engine=engine)
        except SqlValidationError as exc:
            logged("execute_readonly_sql", started, status="invalid", errors=",".join(exc.result.codes("error")))
            return QueryOutput(status="invalid", errors=_issues(exc.result.errors),
                               warnings=_issues(exc.result.warnings), **base)
        except LocalUnsupportedError as exc:
            logged("execute_readonly_sql", started, status="unsupported_locally")
            return QueryOutput(status="unsupported_locally", error=f"LOCAL_UNSUPPORTED: {exc}", **base)
        except QueryTimeoutError as exc:
            logged("execute_readonly_sql", started, status="timeout")
            return QueryOutput(status="timeout", error=str(exc), **base)
        except QueryError as exc:
            logged("execute_readonly_sql", started, status="error")
            return QueryOutput(status="error", error=str(exc)[:2000], **base)
        logged("execute_readonly_sql", started, status="ok", rows=r.row_count, truncated=r.truncated)
        objects = sorted(run_validation(r.tsql, snapshot, ctx).objects)
        return QueryOutput(status="ok", columns=r.columns, rows=json_rows(r.rows), row_count=r.row_count,
                           truncated=r.truncated, row_cap=r.row_cap, sql=r.tsql, elapsed_ms=r.elapsed_ms,
                           warnings=_issues(r.warnings), objects=objects, **base)

    @mcp.tool(annotations=READ_ONLY)
    def execute_documented_procedure(
        procedure: Annotated[str, Field(min_length=1, max_length=200)],
        params: dict[str, Any] | None = None,
    ) -> ProcedureOutput:
        """Run a documented stored procedure with bound parameters. Only procedures in the ontology whose
        signature is documented; the parameters must be exactly the documented ones. Fabric only: locally
        the result is UNAVAILABLE_LOCALLY."""
        started = time.monotonic()
        out = _run_procedure(procedure, params or {}, settings=settings, onto=current_ontology(), engine=engine)
        logged("execute_documented_procedure", started, status=out.status, procedure=out.procedure,
               params=",".join(sorted(params or {})) or "-")  # names only, never values
        return out

    def _report(kind: str, builder, spec: ReportDocumentSpec, results: list[ReportResult]) -> ReportFile:
        started = time.monotonic()
        try:
            out = builder(spec, results)
        except ReportInputError as exc:
            raise ToolError(str(exc)) from exc
        logged(kind, started, pages=out.pages, bytes=out.size_bytes)
        return out

    @mcp.tool(annotations=READ_ONLY)
    def generate_ppt_report(spec: ReportDocumentSpec, results: list[ReportResult]) -> ReportFile:
        """Render a PowerPoint deck from a document plan and the stored results it references. Ends with a
        Definitions & Method slide per request; every slide has the confidentiality footer. Returns the
        file (base64); the server keeps no copy."""
        return _report("generate_ppt_report", lambda s, r: build_pptx(
            s, r, data_mode=mode, footer=settings.REPORT_CONFIDENTIALITY_TEXT,
            max_table_rows=settings.REPORT_PPT_TABLE_ROWS), spec, results)

    @mcp.tool(annotations=READ_ONLY)
    def generate_pdf_report(spec: ReportDocumentSpec, results: list[ReportResult]) -> ReportFile:
        """Render a PDF report (every result row) from a document plan and the stored results it references.
        Ends with Definitions & Method; every page has the confidentiality footer. Returns the file (base64)."""
        return _report("generate_pdf_report", lambda s, r: build_pdf(
            s, r, data_mode=mode, footer=settings.REPORT_CONFIDENTIALITY_TEXT), spec, results)

    @mcp.tool(annotations=READ_ONLY)
    def ontology_status() -> OntologyStatusOutput:
        """The loaded ontology's version and integrity report (findings, waivers) and the state of the
        retrieval index. For the API's admin and health routes; nothing is re-read or rebuilt."""
        with readers:
            return status_snapshot(current_ontology(), store.current if store else retriever)

    def status_snapshot(onto, retriever):
        rep = onto.integrity
        index = getattr(retriever, "index", None)
        try:
            documents = index.collection.count() if index is not None else None
        except Exception:  # noqa: BLE001 - a broken index is reported, not raised
            documents = None
        return OntologyStatusOutput(
            status="ok" if rep.ok else "issues", ontology_name=onto.body.name, ontology_version=onto.body.version,
            data_mode=mode, data_through=data_through, findings=len(rep.findings), waived=len(rep.waived),
            unwaived=[str(f) for f in rep.unwaived], stale_waivers=[str(w) for w in rep.stale_waivers],
            index_mode="full" if store and store.full else "vector" if index is not None else "keyword_only", index_documents=documents)

    return mcp



def main() -> None:  # pragma: no cover - starts a network server
    from fabric_mcp.config import get_settings
    from fabric_mcp.ontology.loader import get_ontology
    from fabric_mcp.ontology.retriever import retriever_from_settings
    from fabric_mcp.sql.engine import check_gold_ready

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    settings = get_settings()
    from fabric_mcp.ontology.uploads import OntologyStore

    seed = settings.resolve(settings.CHROMA_PATH)
    store = None
    if settings.RETRIEVAL_MODE == "full" or settings.MCP_UPLOAD_SECRET or (seed.with_name(seed.name + "_live") / "active.yml").exists():
        store = OntologyStore(settings)
        retriever = store.current
        onto = retriever.onto
    else:
        onto = get_ontology(settings)
        retriever = retriever_from_settings(settings, onto)
    check_gold_ready(settings, onto)
    server = create_server(settings, onto=onto, retriever=retriever, store=store)
    server.run(transport="http", host=settings.MCP_HOST, port=settings.MCP_PORT, path=settings.MCP_PATH,
               show_banner=False)


if __name__ == "__main__":  # pragma: no cover
    main()
