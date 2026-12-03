"""Validated, capped, time-limited, read-only execution of generated T-SQL (plan.md §8).

    validate_sql  ->  row cap (TOP)  ->  local: T-SQL -> SQLite  ->  execute with timeout

Nothing runs unless validation has no hard errors. The row cap fetches one extra row so the result can
say it was truncated. This module is what the MCP tool ``execute_readonly_sql`` calls.
"""
from __future__ import annotations

import sqlite3
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from sqlalchemy import exc as sa_exc
from sqlalchemy.engine import Engine

from fabric_mcp.sql.dialect import LocalUnsupportedError, to_sqlite
from fabric_mcp.sql.engine import gold_engine
from fabric_mcp.sql.mirror_schema import column_type
from fabric_mcp.sql.validator import Issue, ValidationContext, ValidationResult, apply_row_cap, validate_sql

if TYPE_CHECKING:
    from fabric_mcp.config import Settings
    from fabric_mcp.ontology.loader import Ontology


class QueryError(Exception):
    code = "QUERY_FAILED"


class SqlValidationError(QueryError):
    code = "VALIDATION_FAILED"

    def __init__(self, result: ValidationResult) -> None:
        super().__init__("; ".join(f"{i.code}: {i.message}" for i in result.errors))
        self.result = result


class QueryTimeoutError(QueryError):
    code = "QUERY_TIMEOUT"


__all__ = ["LocalUnsupportedError", "QueryError", "QueryResult", "QueryTimeoutError", "SqlValidationError", "execute_readonly"]


@dataclass(frozen=True)
class QueryResult:
    columns: list[str]
    rows: list[tuple[Any, ...]]
    truncated: bool
    row_cap: int
    tsql: str  # the validated, capped T-SQL
    executed_sql: str  # what the engine ran (SQLite locally, T-SQL in azure)
    dialect: str
    elapsed_ms: int
    warnings: tuple[Issue, ...] = field(default=())

    @property
    def row_count(self) -> int:
        return len(self.rows)


_TEXT_COLUMNS: dict[int, frozenset[str]] = {}


def _text_columns(onto: Ontology) -> frozenset[str]:
    """Documented character columns (for T-SQL '+' string concatenation). Cached per ontology object."""
    if id(onto) not in _TEXT_COLUMNS:
        _TEXT_COLUMNS[id(onto)] = frozenset(
            c for cols in onto.column_types.values() for c, t in cols.items() if column_type(t).is_text)
    return _TEXT_COLUMNS[id(onto)]


def _run(engine: Engine, sql: str, timeout_s: int, dialect: str) -> tuple[list[str], list[tuple[Any, ...]]]:
    with engine.connect() as conn:
        dbapi = conn.connection.dbapi_connection
        if dialect == "sqlite":
            deadline = time.monotonic() + timeout_s
            dbapi.set_progress_handler(lambda: 1 if time.monotonic() > deadline else 0, 10_000)
        else:
            dbapi.timeout = timeout_s  # pyodbc query timeout
        try:
            cur = conn.exec_driver_sql(sql)
            columns = list(cur.keys())
            rows = [tuple(r) for r in cur.fetchall()]
        except sa_exc.OperationalError as exc:
            if isinstance(exc.orig, sqlite3.OperationalError) and "interrupted" in str(exc.orig):
                raise QueryTimeoutError(f"query exceeded QUERY_TIMEOUT_S={timeout_s}s") from exc
            raise QueryError(f"execution failed: {exc.orig}") from exc
        except sa_exc.DBAPIError as exc:
            if "timeout" in str(exc.orig).lower():
                raise QueryTimeoutError(f"query exceeded QUERY_TIMEOUT_S={timeout_s}s") from exc
            raise QueryError(f"execution failed: {exc.orig}") from exc
        finally:
            if dialect == "sqlite":
                dbapi.set_progress_handler(None, 0)
    return columns, rows


def execute_readonly(
    sql: str,
    *,
    settings: Settings,
    onto: Ontology,
    ctx: ValidationContext | None = None,
    engine: Engine | None = None,
) -> QueryResult:
    """Validate and run one generated T-SQL query. Raises SqlValidationError, LocalUnsupportedError,
    QueryTimeoutError or QueryError; never runs anything that failed validation."""
    result = validate_sql(sql, onto, ctx)
    if not result.ok:
        raise SqlValidationError(result)
    cap = settings.QUERY_ROW_CAP
    capped = apply_row_cap(result.expression, cap + 1)
    tsql = apply_row_cap(result.expression, cap).sql(dialect="tsql")
    dialect = settings.sql_dialect
    executed = to_sqlite(capped, _text_columns(onto)) if dialect == "sqlite" else capped.sql(dialect="tsql")

    started = time.monotonic()
    columns, rows = _run(engine or gold_engine(settings), executed, settings.QUERY_TIMEOUT_S, dialect)
    truncated = len(rows) > cap
    return QueryResult(
        columns=columns, rows=rows[:cap], truncated=truncated, row_cap=cap, tsql=tsql, executed_sql=executed,
        dialect=dialect, elapsed_ms=int((time.monotonic() - started) * 1000), warnings=result.warnings,
    )
