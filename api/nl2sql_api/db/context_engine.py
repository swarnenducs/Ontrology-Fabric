"""Context-store engine (plan.md §9.1). Separate from the Gold engine: other database, other principal.

local : SQLite file ``CONTEXT_DB_PATH`` with WAL (the MCP server and the graph write concurrently),
        foreign keys on and a busy timeout.
azure : Azure SQL Database via ``mssql+pyodbc`` (ODBC Driver 18, ``Encrypt=yes``), Entra ID token injected
        on every connect from a dedicated read/write identity (``CONTEXT_SQL_AUTH``), ``pool_pre_ping`` and
        ``pool_recycle`` below the token lifetime. Transient Azure SQL errors are retried by ``with_retry``.

The schema is created only by Alembic (``alembic upgrade head``), never by the app.
"""
from __future__ import annotations

import logging
import struct
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any, TypeVar

from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session, sessionmaker


if TYPE_CHECKING:
    from nl2sql_api.config import Settings

log = logging.getLogger(__name__)

# Entra access token for the ODBC driver (msodbcsql.h). The MCP server has its own copy for the Gold
# engine: the two projects share no code.
SQL_COPT_SS_ACCESS_TOKEN = 1256
AZURE_SQL_SCOPE = "https://database.windows.net/.default"
ODBC_DRIVER = "ODBC Driver 18 for SQL Server"


def _token_struct(token: str) -> bytes:
    raw = token.encode("utf-16-le")
    return struct.pack("<i", len(raw)) + raw
T = TypeVar("T")

SQL_TOKEN_SCOPE = AZURE_SQL_SCOPE  # https://database.windows.net/.default also covers Azure SQL Database
POOL_RECYCLE_S = 1800  # Entra access tokens live ~60-90 min
# Azure SQL transient error numbers (failover, throttling, serverless resume, connection reset).
TRANSIENT_SQL_ERRORS = frozenset({4060, 4221, 10053, 10054, 10060, 10928, 10929, 40143, 40197, 40501, 40540,
                                  40613, 40615, 42108, 42109, 49918, 49919, 49920})

_engines: dict[tuple[Any, ...], Engine] = {}
_lock = threading.Lock()


# --------------------------------------------------------------------------- local


def sqlite_engine(path: Path) -> Engine:
    path.parent.mkdir(parents=True, exist_ok=True)
    engine = create_engine(f"sqlite:///{path.as_posix()}", connect_args={"check_same_thread": False, "timeout": 30})

    @event.listens_for(engine, "connect")
    def _pragmas(dbapi_conn, _rec):  # noqa: ANN001
        cur = dbapi_conn.cursor()
        cur.execute("PRAGMA journal_mode=WAL")
        cur.execute("PRAGMA foreign_keys=ON")
        cur.execute("PRAGMA busy_timeout=30000")
        cur.close()

    return engine


# --------------------------------------------------------------------------- azure


def context_credential(settings: Settings):
    from azure.identity import ClientSecretCredential, InteractiveBrowserCredential, ManagedIdentityCredential

    auth = settings.CONTEXT_SQL_AUTH
    if auth == "managed_identity":
        return ManagedIdentityCredential(client_id=settings.CONTEXT_CLIENT_ID) if settings.CONTEXT_CLIENT_ID \
            else ManagedIdentityCredential()
    if auth == "service_principal":
        return ClientSecretCredential(settings.AZURE_TENANT_ID or settings.ENTRA_TENANT_ID,
                                      settings.CONTEXT_CLIENT_ID or settings.AZURE_CLIENT_ID,
                                      settings.AZURE_CLIENT_SECRET.get_secret_value())
    return InteractiveBrowserCredential(tenant_id=settings.AZURE_TENANT_ID or settings.ENTRA_TENANT_ID)


def context_odbc_string(settings: Settings) -> str:
    return (
        f"Driver={{{ODBC_DRIVER}}};Server=tcp:{settings.CONTEXT_SQL_SERVER},1433;"
        f"Database={settings.CONTEXT_SQL_DATABASE};Encrypt=yes;TrustServerCertificate=no;Connection Timeout=30"
    )


def azure_sql_engine(settings: Settings, credential=None) -> Engine:
    from urllib.parse import quote_plus

    import pyodbc  # noqa: F401  (clear ImportError if the driver stack is missing)

    credential = credential or context_credential(settings)
    engine = create_engine(f"mssql+pyodbc:///?odbc_connect={quote_plus(context_odbc_string(settings))}",
                           pool_pre_ping=True, pool_recycle=POOL_RECYCLE_S)

    @event.listens_for(engine, "do_connect")
    def _inject_token(dialect, conn_rec, cargs, cparams):  # noqa: ARG001
        cparams["attrs_before"] = {SQL_COPT_SS_ACCESS_TOKEN: _token_struct(credential.get_token(SQL_TOKEN_SCOPE).token)}

    return engine


# --------------------------------------------------------------------------- factory


def _key(settings: Settings) -> tuple[Any, ...]:
    if settings.is_local:
        return ("sqlite", str(settings.resolve(settings.CONTEXT_DB_PATH)))
    return ("mssql", settings.CONTEXT_SQL_SERVER, settings.CONTEXT_SQL_DATABASE, settings.CONTEXT_SQL_AUTH,
            settings.CONTEXT_CLIENT_ID)


def get_context_engine(settings: Settings) -> Engine:
    """The process-wide context-store engine for ``settings`` (cached per database)."""
    key = _key(settings)
    with _lock:
        if key not in _engines:
            _engines[key] = (sqlite_engine(settings.resolve(settings.CONTEXT_DB_PATH)) if key[0] == "sqlite"
                             else azure_sql_engine(settings))
        return _engines[key]


def session_factory(settings: Settings) -> sessionmaker[Session]:
    return sessionmaker(bind=get_context_engine(settings), expire_on_commit=False)


def dispose_engines() -> None:
    with _lock:
        for e in _engines.values():
            e.dispose()
        _engines.clear()


# --------------------------------------------------------------------------- transient retry


def is_transient(exc: BaseException) -> bool:
    if isinstance(exc, DBAPIError) and exc.connection_invalidated:
        return True
    orig = getattr(exc, "orig", None)
    args = getattr(orig, "args", ()) or ()
    text = " ".join(str(a) for a in args)
    return any(f"({n})" in text or f" {n} " in f" {text} " for n in TRANSIENT_SQL_ERRORS)


def with_retry(fn: Callable[[], T], *, attempts: int = 3, base_delay_s: float = 0.5,
               sleep: Callable[[float], None] = time.sleep) -> T:
    """Run ``fn``; on a transient database error retry with exponential backoff. ``fn`` must be a whole
    transaction (it is re-run from the start)."""
    for attempt in range(1, attempts + 1):
        try:
            return fn()
        except DBAPIError as exc:
            if attempt == attempts or not is_transient(exc):
                raise
            delay = base_delay_s * 2 ** (attempt - 1)
            log.warning("transient database error (attempt %d/%d), retrying in %.1fs: %s", attempt, attempts, delay,
                        type(exc.orig).__name__ if exc.orig else type(exc).__name__)
            sleep(delay)
    raise AssertionError("unreachable")
