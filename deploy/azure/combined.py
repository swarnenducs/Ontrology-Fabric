"""One Azure App Service process. No MCP listener or service-to-service network hop."""
import os
import tempfile
from typing import Literal
from pathlib import Path

from fastapi.staticfiles import StaticFiles
from fabric_mcp.config import Settings as MCPSettings
from fabric_mcp.ontology.uploads import OntologyStore
from fabric_mcp.server import create_server
from fabric_mcp.sql.engine import check_gold_ready
from nl2sql_api.config import Settings as APISettings
from nl2sql_api.db.context_engine import get_context_engine
from nl2sql_api.db.migrate import check_schema_current, upgrade
from nl2sql_api.graph.mcp_gateway import HttpMcpGateway
from nl2sql_api.rest.app import create_app as rest_app
from nl2sql_api.services.container import build_services

ROOT = Path(__file__).resolve().parent


class EmbeddedAPI(APISettings):
    embedded_mcp = True


class EmbeddedMCP(MCPSettings):
    RETRIEVAL_MODE: Literal["full", "hybrid"] = "full"
    embedded_mcp = True


class EasyAuthToken:
    """Pass the App Service access token to the API's existing Entra JWT verifier."""
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            headers = dict(scope["headers"])
            token = headers.get(b"x-ms-token-aad-access-token")
            if token and b"authorization" not in headers:
                scope = {**scope, "headers": [*scope["headers"], (b"authorization", b"Bearer " + token)]}
        await self.app(scope, receive, send)


def assemble(api, mcp, store, *, llm=None):
    onto = store.current.onto
    check_gold_ready(mcp, onto)
    server = create_server(mcp, onto=onto, retriever=store.current, store=store, auth=None)
    gateway = HttpMcpGateway(server, timeout_s=api.MCP_TIMEOUT_S)
    services = build_services(api, mcp=gateway, llm=llm, eval_runner=None)
    app = rest_app(api, services=services)
    if api.is_azure and not api.single_user:
        app.add_middleware(EasyAuthToken)
    app.mount("/", StaticFiles(directory=ROOT / "static", html=True), name="react")
    return app


def create_app():
    import pyodbc

    if "ODBC Driver 18 for SQL Server" not in pyodbc.drivers():
        raise RuntimeError("Azure SQL and Fabric require Microsoft ODBC Driver 18 for SQL Server.")
    api = EmbeddedAPI(_env_file=None, APP_ENV="azure")
    engine = get_context_engine(api)
    if os.getenv("RUN_MIGRATIONS") == "1":
        upgrade(engine)
    check_schema_current(engine)
    scratch = tempfile.TemporaryDirectory(prefix="fabric-index-")
    mcp = EmbeddedMCP(_env_file=None, APP_ENV="azure", CHROMA_PATH=Path(scratch.name) / "index")
    store = OntologyStore(mcp, persistent_source=Path("/home/data/fabric-assistant/active.yml"))
    app = assemble(api, mcp, store)
    app.state.index_directory = scratch
    return app
