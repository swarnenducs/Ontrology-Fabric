"""T-SQL -> SQLite for the local mirror (plan.md §8 "Dialect").

Generation is always T-SQL; locally the validated statement is rewritten and transpiled with sqlglot
(verified against sqlglot 30.37 and SQLite 3.49):

* Supported as-is by sqlglot: ISNULL -> COALESCE, TOP -> LIMIT, NULLIF, OFFSET/FETCH, CONVERT(style),
  CAST(GETDATE() AS DATE), DATEADD -> DATE(x, '+N UNIT', 'floor') (T-SQL month-end semantics; the 'floor'
  modifier needs SQLite >= 3.46).
* Rewritten here, because sqlglot's output is wrong or missing in SQLite:
    TRY_CAST / TRY_CONVERT   -> TRY_CAST_REAL/INT/DATE(x) (NULL on failure; SQLite CAST('abc') gives 0)
    DATEDIFF(unit, a, b)     -> TSQL_DATEDIFF('unit', a, b) (boundary counting; sqlglot uses days/30)
    DATEPART(unit, x)        -> TSQL_DATEPART('unit', x) (sqlglot writes EXTRACT, which SQLite lacks)
    'text' + col             -> 'text' || col (T-SQL string concatenation)
* SQLite functions registered on every local connection (``register_functions``): YEAR, MONTH, DAY,
  LAST_DAY (EOMONTH), DATE_FROM_PARTS, TRY_CAST_*, TSQL_DATEDIFF, STDDEV/STDEV, STDEVP, VAR, VARP.
* LOCAL_UNSUPPORTED (run with APP_ENV=azure instead): PERCENTILE_CONT/DISC ... WITHIN GROUP, MEDIAN,
  CROSS/OUTER APPLY, PIVOT/UNPIVOT, FOR XML/JSON, TOP ... PERCENT / WITH TIES, TABLESAMPLE.
  sqlglot silently drops PIVOT and FOR XML when writing SQLite, so they must be rejected here.
"""
from __future__ import annotations

import logging
import math
import sqlite3
from datetime import date

from sqlglot import exp

# sqlglot logs generic "may be unsupported" warnings while generating SQLite; the cases that matter are
# handled explicitly in this module (rewrites, registered functions or LOCAL_UNSUPPORTED).
logging.getLogger("sqlglot").setLevel(logging.ERROR)

MIN_SQLITE = (3, 46, 0)  # DATE(..., 'floor')

_UNSUPPORTED: dict[str, str] = {
    "PercentileCont": "PERCENTILE_CONT ... WITHIN GROUP",
    "PercentileDisc": "PERCENTILE_DISC ... WITHIN GROUP",
    "WithinGroup": "ordered-set aggregate (WITHIN GROUP)",
    "Median": "MEDIAN",
    "Lateral": "CROSS/OUTER APPLY",
    "Pivot": "PIVOT/UNPIVOT",
    "Unpivot": "PIVOT/UNPIVOT",
    "QueryOption": "query options (FOR XML/JSON, OPTION)",
    "ForClause": "FOR XML/JSON",
    "TableSample": "TABLESAMPLE",
}
_INT_TYPES = {"INT", "BIGINT", "SMALLINT", "TINYINT", "BIT"}
_REAL_TYPES = {"DECIMAL", "NUMERIC", "FLOAT", "REAL", "MONEY", "SMALLMONEY", "DOUBLE"}
_DATE_TYPES = {"DATE", "DATETIME", "DATETIME2", "SMALLDATETIME", "DATETIMEOFFSET"}


class LocalUnsupportedError(Exception):
    """The query needs a T-SQL feature the SQLite mirror cannot run faithfully."""

    code = "LOCAL_UNSUPPORTED"

    def __init__(self, feature: str) -> None:
        super().__init__(f"{feature} is not supported on the local SQLite mirror; run with APP_ENV=azure (Fabric)")
        self.feature = feature


def unsupported_features(stmt: exp.Expression) -> list[str]:
    """Labels of features SQLite cannot run, most specific first."""
    found: list[str] = []
    for node in stmt.walk():
        if isinstance(node, exp.WithinGroup) and isinstance(node.this, (exp.PercentileCont, exp.PercentileDisc)):
            node = node.this  # report PERCENTILE_CONT, not the generic WITHIN GROUP
        label = _UNSUPPORTED.get(type(node).__name__)
        if label is None and isinstance(node, exp.LimitOptions) and (node.args.get("percent") or node.args.get("with_ties")):
            label = "TOP ... PERCENT / WITH TIES"
        if label and label not in found:
            found.append(label)
    return found


def _try_cast_function(value: exp.Expression, to: exp.Expression) -> exp.Expression:
    target = (to.this.name if isinstance(to, exp.DataType) else str(to)).upper()
    if target in _INT_TYPES:
        return exp.Anonymous(this="TRY_CAST_INT", expressions=[value])
    if target in _REAL_TYPES:
        return exp.Anonymous(this="TRY_CAST_REAL", expressions=[value])
    if target in _DATE_TYPES:
        return exp.Anonymous(this="TRY_CAST_DATE", expressions=[value])
    return exp.Cast(this=value, to=exp.DataType.build("TEXT"))  # to text never fails


def _concat(node: exp.Expression, text_columns: frozenset[str]) -> exp.Expression:
    """Turn a chain of '+' that involves text into '||' all the way down (a + b + c is nested)."""
    if isinstance(node, exp.Add) and (_is_text(node.this, text_columns) or _is_text(node.expression, text_columns)):
        return exp.DPipe(this=_concat(node.this, text_columns), expression=_concat(node.expression, text_columns))
    return node


def _is_text(node: exp.Expression, text_columns: frozenset[str]) -> bool:
    node = node.unnest() if isinstance(node, exp.Paren) else node
    if isinstance(node, exp.Literal):
        return node.is_string
    if isinstance(node, exp.Column):
        return node.name in text_columns
    if isinstance(node, (exp.Concat, exp.DPipe, exp.Upper, exp.Lower, exp.Trim, exp.Substring, exp.Left, exp.Right)):
        return True
    if isinstance(node, exp.Cast):
        return node.to.is_type(*exp.DataType.TEXT_TYPES)
    if isinstance(node, exp.Add):
        return _is_text(node.this, text_columns) or _is_text(node.expression, text_columns)
    return False


_TSQL_DAY_ZERO = date(1900, 1, 1)


def _number(node: exp.Expression) -> str:
    if isinstance(node, exp.Neg):
        return "-" + node.this.name
    return node.name


def _is_number(node: exp.Expression | None) -> bool:
    inner = node.this if isinstance(node, exp.Neg) else node
    return isinstance(inner, exp.Literal) and not inner.is_string


def rewrite_for_sqlite(stmt: exp.Expression, text_columns: frozenset[str] = frozenset()) -> exp.Expression:
    """Copy of ``stmt`` with the T-SQL constructs that sqlglot transpiles wrongly replaced."""
    found = unsupported_features(stmt)
    if found:
        raise LocalUnsupportedError(found[0])
    stmt = stmt.copy()

    def transform(node: exp.Expression) -> exp.Expression:
        if isinstance(node, exp.TryCast):
            return _try_cast_function(node.this, node.to)
        if isinstance(node, exp.Convert) and node.args.get("safe"):  # TRY_CONVERT(type, value [, style])
            return _try_cast_function(node.expression, node.this)
        if isinstance(node, exp.DateAdd) and _is_number(node.this):
            # T-SQL reads a number used as a date as days after 1900-01-01 (DATEADD(QUARTER, n, 0) idiom);
            # SQLite would read it as a Julian day number and return a date in 4713 BC.
            node.set("this", exp.Literal.string(_TSQL_DAY_ZERO.fromordinal(_TSQL_DAY_ZERO.toordinal()
                                                                         + int(float(_number(node.this)))).isoformat()))
            return node
        if isinstance(node, exp.DateDiff):
            unit = (node.unit.name if isinstance(node.unit, exp.Expression) else str(node.unit or "DAY")).lower()
            return exp.Anonymous(this="TSQL_DATEDIFF", expressions=[exp.Literal.string(unit), node.expression, node.this])
        if isinstance(node, exp.Extract):  # DATEPART(unit, x): sqlglot writes EXTRACT, which SQLite lacks
            return exp.Anonymous(this="TSQL_DATEPART", expressions=[exp.Literal.string(node.this.name.lower()), node.expression])
        if isinstance(node, exp.Add):
            return _concat(node, text_columns)
        return node

    return stmt.transform(transform)


def to_sqlite(stmt: exp.Expression, text_columns: frozenset[str] = frozenset()) -> str:
    """SQLite SQL for a validated T-SQL statement. Raises LocalUnsupportedError."""
    return rewrite_for_sqlite(stmt, text_columns).sql(dialect="sqlite")


# --------------------------------------------------------------------------- SQLite functions


def _parse_date(value: object) -> date | None:
    if value is None:
        return None
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def _try_real(value: object) -> float | None:
    if value is None:
        return None
    try:
        out = float(str(value).strip())
    except ValueError:
        return None
    return out if math.isfinite(out) else None


def _try_int(value: object) -> int | None:
    if value is None:
        return None
    text = str(value).strip()
    try:
        return int(text)
    except ValueError:
        return None  # T-SQL TRY_CAST('1.5' AS INT) is NULL too


def _try_date(value: object) -> str | None:
    d = _parse_date(value)
    return d.isoformat() if d else None


def _part(fn):
    def inner(value: object) -> int | None:
        d = _parse_date(value)
        return fn(d) if d else None
    return inner


def _last_day(value: object) -> str | None:
    d = _parse_date(value)
    if d is None:
        return None
    import calendar

    return date(d.year, d.month, calendar.monthrange(d.year, d.month)[1]).isoformat()


def _date_from_parts(y: object, m: object, d: object) -> str | None:
    try:
        return date(int(y), int(m), int(d)).isoformat()  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None


def _datediff(unit: str, start: object, end: object) -> int | None:
    """T-SQL DATEDIFF: number of unit boundaries crossed between start and end (date precision)."""
    a, b = _parse_date(start), _parse_date(end)
    if a is None or b is None:
        return None
    u = unit.lower()
    if u in ("year", "yy", "yyyy"):
        return b.year - a.year
    if u in ("quarter", "qq", "q"):
        return (b.year - a.year) * 4 + ((b.month - 1) // 3 - (a.month - 1) // 3)
    if u in ("month", "mm", "m"):
        return (b.year - a.year) * 12 + (b.month - a.month)
    if u in ("week", "wk", "ww"):  # T-SQL weeks start on Sunday (default DATEFIRST 7)
        return ((b.toordinal() + 1) // 7) - ((a.toordinal() + 1) // 7)
    if u in ("day", "dd", "d", "dayofyear", "dy", "y"):
        return (b - a).days
    return None


def _datepart(unit: str, value: object) -> int | None:
    d = _parse_date(value)
    if d is None:
        return None
    u = unit.lower()
    parts = {
        "year": d.year, "yy": d.year, "yyyy": d.year,
        "quarter": (d.month - 1) // 3 + 1, "qq": (d.month - 1) // 3 + 1, "q": (d.month - 1) // 3 + 1,
        "month": d.month, "mm": d.month, "m": d.month,
        "day": d.day, "dd": d.day, "d": d.day,
        "dayofyear": d.timetuple().tm_yday, "dy": d.timetuple().tm_yday, "y": d.timetuple().tm_yday,
        "weekday": d.isoweekday() % 7 + 1, "dw": d.isoweekday() % 7 + 1,  # Sunday = 1 (DATEFIRST 7)
    }
    return parts.get(u)


class _Moments:
    def __init__(self) -> None:
        self.n, self.mean, self.m2 = 0, 0.0, 0.0

    def step(self, value: object) -> None:
        x = _try_real(value)
        if x is None:
            return
        self.n += 1
        delta = x - self.mean
        self.mean += delta / self.n
        self.m2 += delta * (x - self.mean)


class _VarSamp(_Moments):
    def finalize(self) -> float | None:
        return self.m2 / (self.n - 1) if self.n > 1 else None


class _VarPop(_Moments):
    def finalize(self) -> float | None:
        return self.m2 / self.n if self.n > 0 else None


class _StdSamp(_VarSamp):
    def finalize(self) -> float | None:
        v = super().finalize()
        return math.sqrt(v) if v is not None else None


class _StdPop(_VarPop):
    def finalize(self) -> float | None:
        v = super().finalize()
        return math.sqrt(v) if v is not None else None


def register_functions(conn: sqlite3.Connection) -> None:
    det = {"deterministic": True}
    conn.create_function("TRY_CAST_REAL", 1, _try_real, **det)
    conn.create_function("TRY_CAST_INT", 1, _try_int, **det)
    conn.create_function("TRY_CAST_DATE", 1, _try_date, **det)
    conn.create_function("YEAR", 1, _part(lambda d: d.year), **det)
    conn.create_function("MONTH", 1, _part(lambda d: d.month), **det)
    conn.create_function("DAY", 1, _part(lambda d: d.day), **det)
    conn.create_function("LAST_DAY", 1, _last_day, **det)
    conn.create_function("DATE_FROM_PARTS", 3, _date_from_parts, **det)
    conn.create_function("TSQL_DATEDIFF", 3, _datediff, **det)
    conn.create_function("TSQL_DATEPART", 2, _datepart, **det)
    for name, cls in (("STDDEV", _StdSamp), ("STDEV", _StdSamp), ("STDEVP", _StdPop), ("VAR", _VarSamp), ("VARP", _VarPop)):
        conn.create_aggregate(name, 1, cls)


def sqlite_version_ok(version: str = sqlite3.sqlite_version) -> bool:
    return tuple(int(p) for p in version.split(".")[:3]) >= MIN_SQLITE
