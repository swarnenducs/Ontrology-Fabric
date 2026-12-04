"""Gold-data engine factory (plan.md §1.1, §8). The only module that decides how Gold data is reached.

local : an in-memory SQLite connection that ATTACHes data/gold_dbo.sqlite **read-only** as schema ``dbo``,
        with ``PRAGMA query_only`` and the T-SQL helper functions from ``dialect.register_functions``.
azure : Microsoft Fabric SQL endpoint via SQLAlchemy ``mssql+pyodbc`` (ODBC Driver 18), Entra ID access
        token injected on every connect, ``ApplicationIntent=ReadOnly``. ``pyodbc`` and ``azure-identity``
        are imported lazily so a local setup runs without the ODBC driver.

Gold data and the context store never share an engine or a principal (plan.md §1.1).
"""
from __future__ import annotations

import sqlite3
import struct
import threading
from pathlib import Path
from typing import TYPE_CHECKING, Any

from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine
from sqlalchemy.pool import NullPool

from fabric_mcp.sql.dialect import MIN_SQLITE, register_functions, sqlite_version_ok

if TYPE_CHECKING:
    from fabric_mcp.config import Settings
    from fabric_mcp.ontology.loader import Ontology

SQL_COPT_SS_ACCESS_TOKEN = 1256  # msodbcsql.h
FABRIC_SCOPE = "https://database.windows.net/.default"
ODBC_DRIVER = "ODBC Driver 18 for SQL Server"

_engines: dict[tuple[Any, ...], Engine] = {}
_lock = threading.Lock()


class GoldNotReadyError(RuntimeError):
    """The Gold data source is missing or incomplete (startup check)."""


# --------------------------------------------------------------------------- local


def _sqlite_creator(path: Path):
    uri = path.resolve().as_uri() + "?mode=ro"

    def connect() -> sqlite3.Connection:
        conn = sqlite3.connect("file::memory:", uri=True, check_same_thread=False)
        conn.execute("ATTACH DATABASE ? AS dbo", (uri,))
        conn.execute("PRAGMA query_only = ON")
        register_functions(conn)
        return conn

    return connect


def local_engine(path: Path) -> Engine:
    return create_engine("sqlite://", creator=_sqlite_creator(path), poolclass=NullPool)


# --------------------------------------------------------------------------- azure


def _token_struct(token: str) -> bytes:
    raw = token.encode("utf-16-le")
    return struct.pack("<i", len(raw)) + raw


def _fabric_credential(settings: Settings):
    """Token source for Fabric SQL (same scope as Azure SQL: database.windows.net).

    Modes (``FABRIC_AUTH``), aligned with Fabric-Flow-Platform:
    - ``cli`` — ``az login`` via AzureCliCredential
    - ``managed_identity`` — system or user-assigned MI (``AZURE_CLIENT_ID`` for UAMI)
    - ``default`` — DefaultAzureCredential; when ``FABRIC_PREFER_CLI_CREDENTIAL`` try CLI first
    - ``service_principal`` — app registration secret
    - ``interactive`` — browser login (dev fallback)
    """
    from azure.identity import (
        AzureCliCredential,
        ChainedTokenCredential,
        ClientSecretCredential,
        DefaultAzureCredential,
        InteractiveBrowserCredential,
        ManagedIdentityCredential,
    )

    auth = settings.FABRIC_AUTH
    tenant = settings.AZURE_TENANT_ID or getattr(settings, "ENTRA_TENANT_ID", None)
    if auth == "service_principal":
        return ClientSecretCredential(settings.AZURE_TENANT_ID, settings.AZURE_CLIENT_ID,
                                      settings.AZURE_CLIENT_SECRET.get_secret_value())
    if auth == "managed_identity":
        return (ManagedIdentityCredential(client_id=settings.AZURE_CLIENT_ID)
                if settings.AZURE_CLIENT_ID else ManagedIdentityCredential())
    if auth == "cli":
        return AzureCliCredential()
    if auth == "default":
        default = DefaultAzureCredential(exclude_interactive_browser_credential=False)
        if settings.FABRIC_PREFER_CLI_CREDENTIAL:
            return ChainedTokenCredential(AzureCliCredential(), default)
        return default
    return InteractiveBrowserCredential(tenant_id=tenant)


def fabric_odbc_string(settings: Settings) -> str:
    return (
        f"Driver={{{ODBC_DRIVER}}};Server=tcp:{settings.FABRIC_SQL_ENDPOINT},1433;"
        f"Database={settings.FABRIC_DATABASE};Encrypt=yes;TrustServerCertificate=no;"
        f"ApplicationIntent=ReadOnly;Connection Timeout=30"
    )


def fabric_engine(settings: Settings, credential=None) -> Engine:
    from urllib.parse import quote_plus

    import pyodbc  # noqa: F401  (fail early with a clear ImportError if the driver stack is missing)

    credential = credential or _fabric_credential(settings)
    engine = create_engine(f"mssql+pyodbc:///?odbc_connect={quote_plus(fabric_odbc_string(settings))}",
                           pool_pre_ping=True, pool_recycle=1800)

    @event.listens_for(engine, "do_connect")
    def _inject_token(dialect, conn_rec, cargs, cparams):  # noqa: ARG001
        token = credential.get_token(FABRIC_SCOPE).token
        cparams["attrs_before"] = {SQL_COPT_SS_ACCESS_TOKEN: _token_struct(token)}

    return engine


# --------------------------------------------------------------------------- factory + readiness


def gold_engine(settings: Settings) -> Engine:
    """The process-wide Gold engine for ``settings`` (cached per data source)."""
    if settings.sql_dialect == "sqlite":
        key: tuple[Any, ...] = ("sqlite", str(settings.resolve(settings.GOLD_DB_PATH)))
    else:
        key = ("tsql", settings.FABRIC_SQL_ENDPOINT, settings.FABRIC_DATABASE, settings.FABRIC_AUTH)
    with _lock:
        if key not in _engines:
            _engines[key] = (local_engine(settings.resolve(settings.GOLD_DB_PATH)) if key[0] == "sqlite"
                             else fabric_engine(settings))
        return _engines[key]


def check_gold_ready(settings: Settings, onto: Ontology) -> None:
    """Startup check (plan.md §1.1). local: the mirror exists, is seeded and SQLite is new enough.
    azure: ``SELECT 1`` on Fabric (the ontology drift check is scripts/check_fabric_drift.py)."""
    if settings.sql_dialect != "sqlite":
        from sqlalchemy import text

        with gold_engine(settings).connect() as conn:
            conn.execute(text("SELECT 1"))
        return
    problems: list[str] = []
    if not sqlite_version_ok():
        problems.append(f"SQLite {sqlite3.sqlite_version} is too old; need >= {'.'.join(map(str, MIN_SQLITE))}")
    path = settings.resolve(settings.GOLD_DB_PATH)
    if not path.is_file():
        raise GoldNotReadyError(f"local Gold mirror not found at {path}: run python scripts/seed_gold_mirror.py")
    with sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True) as conn:
        present = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        for obj in sorted(onto.mirror_objects):
            name = obj.split(".", 1)[1]
            if name not in present:
                problems.append(f"mirror table {obj} is missing")
            elif conn.execute(f'SELECT COUNT(*) FROM "{name}"').fetchone()[0] == 0:
                problems.append(f"mirror table {obj} is empty")
    if problems:
        raise GoldNotReadyError("local Gold mirror is not ready: " + "; ".join(problems)
                                + " (re-run python scripts/seed_gold_mirror.py)")
