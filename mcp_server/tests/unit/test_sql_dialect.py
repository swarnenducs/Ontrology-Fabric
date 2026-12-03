"""T-SQL -> SQLite (fabric_mcp/sql/dialect.py). Every case is executed on SQLite, not only compared as text."""
from __future__ import annotations

import sqlite3

import pytest
import sqlglot

from fabric_mcp.sql.dialect import LocalUnsupportedError, register_functions, sqlite_version_ok, to_sqlite, unsupported_features

pytestmark = [pytest.mark.env_local, pytest.mark.gate_pr]


@pytest.fixture(scope="module")
def conn():
    c = sqlite3.connect(":memory:")
    register_functions(c)
    c.execute("CREATE TABLE t (S TEXT, N TEXT, D TEXT, P REAL, K TEXT)")
    c.executemany("INSERT INTO t VALUES (?,?,?,?,?)", [
        ("abc", "12.5", "2026-03-31", 10.0, "a"),
        (None, "x9", "2026-01-15", 20.0, "a"),
        ("de", "7", "bad-date", 30.0, "b"),
    ])
    yield c
    c.close()


def run(conn: sqlite3.Connection, tsql: str, text_columns: frozenset[str] = frozenset()):
    sql = to_sqlite(sqlglot.parse_one(tsql, read="tsql"), text_columns)
    return sql, conn.execute(sql).fetchall()


def test_sqlite_is_new_enough_for_dateadd_floor() -> None:
    assert sqlite_version_ok()
    assert not sqlite_version_ok("3.45.3")


def test_isnull(conn) -> None:
    sql, rows = run(conn, "SELECT ISNULL(t.S, '') AS s FROM t AS t ORDER BY t.P")
    assert "COALESCE" in sql and [r[0] for r in rows] == ["abc", "", "de"]


def test_top(conn) -> None:
    sql, rows = run(conn, "SELECT TOP (2) t.P FROM t AS t ORDER BY t.P")
    assert "LIMIT 2" in sql and rows == [(10.0,), (20.0,)]


def test_nullif(conn) -> None:
    _, rows = run(conn, "SELECT SUM(t.P) / NULLIF(SUM(t.P) - 60, 0) AS r FROM t AS t")
    assert rows == [(None,)]


@pytest.mark.parametrize("tsql, expected", [
    ("SELECT DATEADD(MONTH, -1, '2026-03-31') AS d", "2026-02-28"),  # T-SQL clamps to month end
    ("SELECT DATEADD(MONTH, -12, '2026-10-19') AS d", "2025-10-19"),
    ("SELECT DATEADD(YEAR, -1, '2024-02-29') AS d", "2023-02-28"),
    ("SELECT DATEADD(QUARTER, 1, '2026-11-30') AS d", "2027-02-28"),
    ("SELECT DATEADD(DAY, 30, '2026-12-03') AS d", "2027-01-02"),
    ("SELECT DATEADD(WEEK, 2, '2026-12-03') AS d", "2026-12-17"),
    ("SELECT EOMONTH('2026-02-10') AS d", "2026-02-28"),
    ("SELECT DATEFROMPARTS(2026, 10, 1) AS d", "2026-10-01"),
    # a number used as a date is days after 1900-01-01 (start-of-period idiom), not a Julian day
    ("SELECT DATEADD(QUARTER, DATEDIFF(QUARTER, 0, '2026-12-03') + 1, 0) AS d", "2027-01-01"),
    ("SELECT DATEADD(QUARTER, DATEDIFF(QUARTER, 0, '2026-12-03') + 2, 0) AS d", "2027-04-01"),
    ("SELECT DATEADD(MONTH, DATEDIFF(MONTH, 0, '2026-12-03'), 0) AS d", "2026-12-01"),
    ("SELECT DATEADD(DAY, 1, -1) AS d", "1900-01-01"),
])
def test_date_arithmetic(conn, tsql: str, expected: str) -> None:
    assert run(conn, tsql)[1] == [(expected,)]


@pytest.mark.parametrize("tsql, expected", [
    ("SELECT DATEDIFF(MONTH, '2026-01-31', '2026-02-01') AS n", 1),  # boundaries, not days/30
    ("SELECT DATEDIFF(YEAR, '2025-12-31', '2026-01-01') AS n", 1),
    ("SELECT DATEDIFF(QUARTER, '2026-03-31', '2026-04-01') AS n", 1),
    ("SELECT DATEDIFF(DAY, '2026-01-01', '2026-03-01') AS n", 59),
    ("SELECT DATEPART(QUARTER, '2026-12-03') AS n", 4),
    ("SELECT YEAR('2026-12-03') AS n", 2026),
    ("SELECT MONTH('2026-12-03') AS n", 12),
    ("SELECT DAY('2026-12-03') AS n", 3),
])
def test_date_parts_and_diffs(conn, tsql: str, expected: int) -> None:
    assert run(conn, tsql)[1] == [(expected,)]


def test_getdate_becomes_current_date(conn) -> None:
    sql, rows = run(conn, "SELECT CAST(GETDATE() AS DATE) AS d")
    assert len(rows[0][0]) == 10


def test_try_cast_returns_null_on_failure(conn) -> None:
    sql, rows = run(conn, """SELECT TRY_CAST(t.N AS DECIMAL(18,6)) AS r, TRY_CAST(t.N AS INT) AS i,
                                    TRY_CAST(t.D AS DATE) AS d FROM t AS t ORDER BY t.P""")
    assert "TRY_CAST_REAL" in sql
    assert rows == [(12.5, None, "2026-03-31"), (None, None, "2026-01-15"), (7.0, 7, None)]
    # plain SQLite CAST would have returned 0 instead of NULL:
    assert conn.execute("SELECT CAST('x9' AS INTEGER)").fetchone() == (0,)


def test_try_convert(conn) -> None:
    assert run(conn, "SELECT TRY_CONVERT(INT, 'x') AS i")[1] == [(None,)]


def test_string_concatenation_with_plus(conn) -> None:
    _, rows = run(conn, "SELECT t.S + '-' + t.K AS s FROM t AS t WHERE t.P = 10", frozenset({"S", "K"}))
    assert rows == [("abc-a",)]
    _, rows = run(conn, "SELECT t.P + 1 AS n FROM t AS t WHERE t.P = 10")  # numbers still add
    assert rows == [(11.0,)]


def test_stdev_and_var(conn) -> None:
    _, rows = run(conn, "SELECT STDEV(t.P) AS s, STDEVP(t.P) AS sp, VAR(t.P) AS v FROM t AS t")
    s, sp, v = rows[0]
    assert round(s, 6) == 10.0 and round(v, 6) == 100.0 and round(sp, 4) == 8.165


def test_iif_and_offset_fetch(conn) -> None:
    _, rows = run(conn, "SELECT IIF(t.P > 15, 'y', 'n') AS f FROM t AS t ORDER BY t.P OFFSET 1 ROWS FETCH NEXT 1 ROWS ONLY")
    assert rows == [("y",)]


@pytest.mark.parametrize("tsql, feature", [
    ("SELECT PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY t.P) OVER () AS m FROM t AS t", "PERCENTILE_CONT"),
    ("SELECT PERCENTILE_DISC(0.5) WITHIN GROUP (ORDER BY t.P) OVER () AS m FROM t AS t", "PERCENTILE_DISC"),
    ("SELECT t.P FROM t AS t CROSS APPLY (SELECT TOP 1 u.P FROM t AS u) AS x", "APPLY"),
    ("SELECT t.P FROM t AS t OUTER APPLY (SELECT TOP 1 u.P FROM t AS u) AS x", "APPLY"),
    ("SELECT TOP 10 PERCENT t.P FROM t AS t", "PERCENT"),
    ("SELECT p.a FROM t AS t PIVOT (SUM(t.P) FOR t.K IN ([a], [b])) AS p", "PIVOT"),
    ("SELECT t.P FROM t AS t FOR XML PATH('')", "FOR XML"),
])
def test_local_unsupported(tsql: str, feature: str) -> None:
    stmt = sqlglot.parse_one(tsql, read="tsql")
    assert unsupported_features(stmt)
    with pytest.raises(LocalUnsupportedError) as exc:
        to_sqlite(stmt)
    assert exc.value.code == "LOCAL_UNSUPPORTED" and feature in exc.value.feature
    assert "APP_ENV=azure" in str(exc.value)


def test_rewrite_does_not_mutate_input() -> None:
    stmt = sqlglot.parse_one("SELECT TRY_CAST(t.N AS INT) AS i FROM t AS t", read="tsql")
    before = stmt.sql(dialect="tsql")
    to_sqlite(stmt)
    assert stmt.sql(dialect="tsql") == before
