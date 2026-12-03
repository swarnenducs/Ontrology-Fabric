"""The FastMCP server (fabric_mcp/server.py) through a real MCP client, in process, on the local mirror:
the seven tools, their statuses, defence in depth, error masking, reports and azure auth."""
from __future__ import annotations

import base64
import io
import time

import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastmcp import Client
from pptx import Presentation
from starlette.testclient import TestClient

from fabric_mcp import server as srv_mod
from fabric_mcp.config import Settings
from fabric_mcp.ontology.loader import Ontology
from fabric_mcp.ontology.retriever import Retriever
from fabric_mcp.reports.pdf_report import build_pdf
from fabric_mcp.server import EntraCallerVerifier, create_server, entra_verifier
from fabric_mcp.sql.executor import QueryTimeoutError
from fabric_mcp.tools.models import ReportDocumentSpec, ReportResult

pytestmark = [pytest.mark.env_local, pytest.mark.gate_pr]

TOOLS = {"resolve_ontology", "describe_object", "validate_sql", "execute_readonly_sql",
         "execute_documented_procedure", "generate_ppt_report", "generate_pdf_report", "ontology_status"}
Q1 = "What is the agreement price for each product on agreement 0000012345?"
PRICE_SQL = ("SELECT TOP (500) i.AGREEMENT_NUM, i.AGREEMENT_PROD_NUM, i.AGREEMENT_DERIVED_EA_AMOUNT "
             "FROM dbo.fact_agreement_item AS i WHERE i.AGREEMENT_NUM = '0000012345' AND i.CONDITION_TYPE = 'ZBPR' "
             "AND ISNULL(i.AGREEMENT_DEL_IND, '') <> 'X'")


@pytest.fixture(scope="module")
def mirror_settings() -> Settings:
    return Settings(_env_file=None, APP_ENV="local")  # the committed mirror (data/gold_dbo.sqlite)


@pytest.fixture(scope="module")
def server(mirror_settings: Settings, ontology: Ontology):
    return create_server(mirror_settings, onto=ontology, retriever=Retriever(ontology))


async def call(server, tool: str, args: dict, raise_on_error: bool = True):
    async with Client(server) as c:
        return await c.call_tool(tool, args, raise_on_error=raise_on_error)


async def test_read_only_tools_with_schemas(server) -> None:
    async with Client(server) as c:
        tools = {t.name: t for t in await c.list_tools()}
    assert set(tools) == TOOLS
    for t in tools.values():
        assert t.annotations.read_only_hint is True and t.annotations.destructive_hint is False
        assert t.output_schema and t.output_schema.get("type") == "object", t.name
        assert t.description


async def test_ontology_status(server, ontology: Ontology) -> None:
    out = (await call(server, "ontology_status", {})).structured_content
    assert out["status"] == "ok" and out["ontology_version"] == ontology.body.version
    assert out["findings"] == len(ontology.integrity.findings) and out["unwaived"] == []
    assert out["index_mode"] == "keyword_only" and out["data_mode"] == "local_mirror"


async def test_resolve_ontology(server) -> None:
    out = (await call(server, "resolve_ontology", {"question": Q1})).structured_content
    assert out["status"] == "ok" and "dbo.fact_agreement_item" in out["core_objects"]
    assert out["context"]["join_plan"] and "fact_agreement_item" in out["context_yaml"]


async def test_resolve_ontology_not_documented_and_clarified(server) -> None:
    out = (await call(server, "resolve_ontology", {"question": "Sum CHURN_RATE by rep"})).structured_content
    assert out["status"] == "not_documented" and any("CHURN_RATE" in m for m in out["not_documented"])
    q = "What's the price of SKU 12345?"
    plain = (await call(server, "resolve_ontology", {"question": q})).structured_content
    clarified = (await call(server, "resolve_ontology", {
        "question": q, "clarifications": [{"term": "price", "meaning": "agreement price"}]})).structured_content
    assert "dbo.fact_agreement_item" not in plain["core_objects"]
    assert "dbo.fact_agreement_item" in clarified["core_objects"]


async def test_describe_object(server) -> None:
    out = (await call(server, "describe_object", {"name": "ZBGP"})).structured_content
    assert out["status"] == "ok" and out["matches"][0]["kind"] == "condition_code"
    out = (await call(server, "describe_object", {"name": "churn_rate"})).structured_content
    assert out["status"] == "not_documented"


async def test_validate_sql(server) -> None:
    ok = (await call(server, "validate_sql", {"sql": PRICE_SQL})).structured_content
    assert ok["status"] == "ok" and ok["objects"] == ["dbo.fact_agreement_item"]
    bad = (await call(server, "validate_sql", {"sql": "SELECT i.AGREEMENT_NUM FROM fact_agreement_item AS i"})).structured_content
    assert bad["status"] == "invalid" and bad["errors"]


@pytest.mark.parametrize("sql", [
    "DROP TABLE dbo.fact_claims",
    "EXEC dbo.usp_CPQ_DiscountComparison",
    "SELECT 1; DELETE FROM dbo.fact_claims",
    "UPDATE dbo.fact_claims SET CLAIM_SUB_TOTAL_2 = 0",
])
async def test_sec09_unsafe_sql_is_blocked_and_never_executed(mirror_settings, ontology, sql: str) -> None:
    """SEC-09: whatever the model was talked into, the server refuses before touching the database."""
    class ExplodingEngine:
        def connect(self):
            raise AssertionError("the database was reached")

    s = create_server(mirror_settings, onto=ontology, retriever=Retriever(ontology), engine=ExplodingEngine())
    out = (await call(s, "execute_readonly_sql", {"sql": sql})).structured_content
    assert out["status"] == "invalid" and out["errors"] and out["rows"] == []


async def test_execute_readonly_sql_runs_on_the_mirror(server, mirror_settings) -> None:
    out = (await call(server, "execute_readonly_sql", {"sql": PRICE_SQL})).structured_content
    assert out["status"] == "ok" and out["columns"] == ["AGREEMENT_NUM", "AGREEMENT_PROD_NUM", "AGREEMENT_DERIVED_EA_AMOUNT"]
    assert out["row_count"] == len(out["rows"]) > 0 and all(isinstance(r[2], float) for r in out["rows"])
    assert out["data_mode"] == "local_mirror" and out["data_through"] and out["objects"] == ["dbo.fact_agreement_item"]
    assert out["sql"].startswith("SELECT TOP")


async def test_row_cap_is_enforced(ontology) -> None:
    s = create_server(Settings(_env_file=None, QUERY_ROW_CAP=5), onto=ontology, retriever=Retriever(ontology))
    out = (await call(s, "execute_readonly_sql", {"sql": "SELECT c.CLAIM_NUM FROM dbo.fact_claims AS c"})).structured_content
    assert out["status"] == "ok" and out["row_count"] == 5 and out["truncated"] is True and out["row_cap"] == 5


async def test_local_unsupported_feature(server) -> None:
    sql = ("SELECT PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY i.AGREEMENT_DERIVED_EA_AMOUNT) OVER () AS m "
           "FROM dbo.fact_agreement_item AS i WHERE i.CONDITION_TYPE = 'ZBPR' AND ISNULL(i.AGREEMENT_DEL_IND, '') <> 'X'")
    out = (await call(server, "execute_readonly_sql", {"sql": sql})).structured_content
    assert out["status"] == "unsupported_locally" and "LOCAL_UNSUPPORTED" in out["error"]


async def test_timeout_and_db_errors_are_statuses(server, monkeypatch) -> None:
    def timeout(*a, **k):
        raise QueryTimeoutError("query exceeded QUERY_TIMEOUT_S=60s")
    monkeypatch.setattr(srv_mod, "execute_readonly", timeout)
    out = (await call(server, "execute_readonly_sql", {"sql": PRICE_SQL})).structured_content
    assert out["status"] == "timeout" and "QUERY_TIMEOUT_S" in out["error"]


async def test_procedures_are_unavailable_locally(server) -> None:
    out = (await call(server, "execute_documented_procedure", {
        "procedure": "dbo.usp_CPQ_DiscountComparison", "params": {}})).structured_content
    assert out["status"] == "unavailable_locally"
    out = (await call(server, "execute_documented_procedure", {"procedure": "dbo.usp_x"})).structured_content
    assert out["status"] == "not_documented"


async def test_unexpected_errors_are_masked(mirror_settings, ontology, monkeypatch) -> None:
    r = Retriever(ontology)
    monkeypatch.setattr(r, "retrieve", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("C:/secret/path pwd=x")))
    s = create_server(mirror_settings, onto=ontology, retriever=r)
    res = await call(s, "resolve_ontology", {"question": "x"}, raise_on_error=False)
    text = " ".join(c.text for c in res.content)
    assert res.is_error and "secret" not in text and "pwd" not in text


async def test_bad_input_is_rejected(server) -> None:
    res = await call(server, "execute_readonly_sql", {"sql": ""}, raise_on_error=False)
    assert res.is_error
    res = await call(server, "validate_sql", {"sql": "SELECT 1", "grounding": {"unknown_flag": True}}, raise_on_error=False)
    assert res.is_error


# --------------------------------------------------------------------------- reports


def report_inputs(rows: list[list]) -> tuple[dict, list[dict]]:
    spec = {
        "title": "Agreement 0000012345 prices", "subtitle": "Sample export",
        "sections": [
            {"heading": "Summary", "kind": "bullets", "bullets": [f"{len(rows)} priced products", "Agreement price (ZBPR)"]},
            {"heading": "Prices per product", "kind": "table", "request_id": "r-1"},
            {"heading": "Price per product", "kind": "chart", "request_id": "r-1",
             "chart": {"type": "bar", "x": "AGREEMENT_PROD_NUM", "y": ["AGREEMENT_DERIVED_EA_AMOUNT"]}},
            {"heading": "Notes", "kind": "text", "text": "Prices are per each (EA)."},
        ],
        "definitions_and_method": [{
            "request_id": "r-1", "question": Q1, "objects": ["dbo.fact_agreement_item"],
            "formulas": ["fact_agreement_item.AGREEMENT_DERIVED_EA_AMOUNT"],
            "filters": ["CONDITION_TYPE = 'ZBPR'", "ISNULL(AGREEMENT_DEL_IND, '') <> 'X'"],
            "as_of": "2026-10-19", "data_mode": "local_mirror"}],
    }
    results = [{"request_id": "r-1", "columns": ["AGREEMENT_NUM", "AGREEMENT_PROD_NUM", "AGREEMENT_DERIVED_EA_AMOUNT"],
                "rows": rows}]
    return spec, results


async def _mirror_rows(server) -> list[list]:
    return (await call(server, "execute_readonly_sql", {"sql": PRICE_SQL})).structured_content["rows"]


async def test_ppt_report_from_a_mirror_query(server, mirror_settings) -> None:
    spec, results = report_inputs(await _mirror_rows(server))
    out = (await call(server, "generate_ppt_report", {"spec": spec, "results": results})).structured_content
    content = base64.b64decode(out["content_base64"])
    assert out["format"] == "pptx" and out["size_bytes"] == len(content) and out["file_name"].endswith(".pptx")
    deck = Presentation(io.BytesIO(content))
    slides = list(deck.slides)
    assert len(slides) == out["pages"]
    texts = [" ".join(sh.text_frame.text for sh in s.shapes if sh.has_text_frame) for s in slides]
    assert all(mirror_settings.REPORT_CONFIDENTIALITY_TEXT in t for t in texts)  # footer on every slide
    assert "Definitions & Method" in texts[-1]
    last_table = next(sh.table for sh in slides[-1].shapes if sh.has_table)
    cells = {last_table.cell(i, 0).text: last_table.cell(i, 1).text for i in range(len(last_table.rows))}
    assert cells["Objects"] == "dbo.fact_agreement_item" and "ZBPR" in cells["Filters"] and cells["As of"] == "2026-10-19"
    assert "Synthetic" in cells["Data"]
    assert any(sh.has_chart for s in slides for sh in s.shapes)


async def test_pdf_report_from_a_mirror_query(server, mirror_settings) -> None:
    spec, results = report_inputs(await _mirror_rows(server))
    out = (await call(server, "generate_pdf_report", {"spec": spec, "results": results})).structured_content
    content = base64.b64decode(out["content_base64"])
    assert content.startswith(b"%PDF") and out["content_type"] == "application/pdf" and out["pages"] >= 2
    # the same document uncompressed, so the text can be checked without a PDF reader
    raw = base64.b64decode(build_pdf(ReportDocumentSpec.model_validate(spec),
                                     [ReportResult.model_validate(r) for r in results], data_mode="local_mirror",
                                     footer=mirror_settings.REPORT_CONFIDENTIALITY_TEXT, compress=False).content_base64)
    assert raw.count(mirror_settings.REPORT_CONFIDENTIALITY_TEXT.encode()) == out["pages"]
    assert b"Definitions &amp; Method" in raw or b"Definitions & Method" in raw
    for value in (b"dbo.fact_agreement_item", b"2026-10-19", b"Synthetic data"):
        assert value in raw


def test_pdf_tables_keep_every_row_and_ppt_shows_a_capped_sample(mirror_settings) -> None:
    spec, results = report_inputs([["A", f"P{i:03d}", float(i)] for i in range(200)])
    spec["sections"] = [spec["sections"][1]]
    s, r = ReportDocumentSpec.model_validate(spec), [ReportResult.model_validate(x) for x in results]
    raw = base64.b64decode(build_pdf(s, r, data_mode="local_mirror", footer="F", compress=False).content_base64)
    assert b"P199" in raw and b"P000" in raw
    from fabric_mcp.reports.pptx_report import build_pptx

    deck = Presentation(io.BytesIO(base64.b64decode(build_pptx(s, r, data_mode="local_mirror", footer="F",
                                                               max_table_rows=60).content_base64)))
    text = " ".join(sh.text_frame.text for sl in deck.slides for sh in sl.shapes if sh.has_text_frame)
    assert "Showing 60 of 200 rows" in text


@pytest.mark.parametrize("change, message", [
    (lambda spec, res: spec["sections"].append({"heading": "X", "kind": "table", "request_id": "r-9"}), "r-9"),
    (lambda spec, res: spec["sections"][2]["chart"].update(y=["AGREEMENT_NUM"]), "not numeric"),
    (lambda spec, res: spec["sections"][2]["chart"].update(x="NOPE"), "NOPE"),
])
async def test_report_plan_must_fit_the_results(server, change, message: str) -> None:
    spec, results = report_inputs(await _mirror_rows(server))
    change(spec, results)
    res = await call(server, "generate_pdf_report", {"spec": spec, "results": results}, raise_on_error=False)
    assert res.is_error and message in res.content[0].text  # a ToolError message the caller may see


async def test_method_page_is_mandatory(server) -> None:
    spec, results = report_inputs([])
    spec["definitions_and_method"] = []
    res = await call(server, "generate_ppt_report", {"spec": spec, "results": results}, raise_on_error=False)
    assert res.is_error


# --------------------------------------------------------------------------- auth


def test_local_server_has_no_auth_and_azure_uses_entra(mirror_settings, azure_settings, ontology) -> None:
    assert create_server(mirror_settings, onto=ontology, retriever=Retriever(ontology)).auth is None
    v = entra_verifier(azure_settings)
    tenant = azure_settings.MCP_AUTH_TENANT_ID
    assert v.jwks_uri == f"https://login.microsoftonline.com/{tenant}/discovery/v2.0/keys"
    assert v.issuer == f"https://login.microsoftonline.com/{tenant}/v2.0"
    assert v.audience == azure_settings.MCP_AUTH_AUDIENCE and v.allowed_client_ids == {"api-client-id"}


@pytest.fixture(scope="module")
def rsa_key():
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
    return key, pem


ISS, AUD = "https://login.microsoftonline.com/tid/v2.0", "api://fabric-gold-mcp-test"


def _token(key, **claims) -> str:
    now = int(time.time())
    body = {"iss": ISS, "aud": AUD, "iat": now, "nbf": now, "exp": now + 600, "azp": "api-client-id", "sub": "s"} | claims
    return jwt.encode({k: v for k, v in body.items() if v is not None}, key, algorithm="RS256")


@pytest.mark.parametrize("claims, accepted", [
    ({}, True),
    ({"azp": None, "appid": "api-client-id"}, True),
    ({"azp": "some-other-app"}, False),
    ({"aud": "api://someone-else"}, False),
    ({"iss": "https://evil.example/v2.0"}, False),
    ({"exp": int(time.time()) - 60}, False),
])
async def test_entra_caller_verifier(rsa_key, claims: dict, accepted: bool) -> None:
    key, pem = rsa_key
    v = EntraCallerVerifier(public_key=pem.decode(), issuer=ISS, audience=AUD, allowed_client_ids=["api-client-id"])
    assert (await v.verify_token(_token(key, **claims)) is not None) is accepted


def test_http_endpoint_rejects_calls_without_a_valid_token(azure_settings, ontology, rsa_key) -> None:
    key, pem = rsa_key
    verifier = EntraCallerVerifier(public_key=pem.decode(), issuer=ISS, audience=AUD, allowed_client_ids=["api-client-id"])
    app = create_server(azure_settings, onto=ontology, retriever=Retriever(ontology), auth=verifier).http_app(path="/mcp")
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
    headers = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}
    with TestClient(app) as client:
        assert client.post("/mcp", json=body, headers=headers).status_code == 401
        bad = _token(key, azp="some-other-app")
        assert client.post("/mcp", json=body, headers=headers | {"Authorization": f"Bearer {bad}"}).status_code == 401
        good = _token(key)
        assert client.post("/mcp", json=body, headers=headers | {"Authorization": f"Bearer {good}"}).status_code != 401

