"""``execute_documented_procedure`` (plan.md §10, tool 5).

A procedure runs only when all of these hold:
1. it is listed in the ontology's ``stored_procedures`` (otherwise NOT_DOCUMENTED);
2. the environment can run procedures (``APP_ENV=azure``; locally: UNAVAILABLE_LOCALLY);
3. its signature is documented in ``procedure_signatures.yml`` (otherwise NOT_DOCUMENTED: no guessing of
   parameters);
4. the given parameters are exactly the documented input parameters, each value converts to its declared
   type (unknown or missing names, or a bad value -> invalid_parameters; nothing runs).

Values are always bound (``?`` placeholders), never put into the SQL text. Names in the statement come from
the ontology/overlay only and are checked against a strict identifier pattern. The transaction is rolled
back after the call, so a procedure cannot leave changes behind even if it tried to write.
"""
from __future__ import annotations

import re
import time
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from fabric_mcp.config import Settings
from fabric_mcp.ontology.loader import Ontology
from fabric_mcp.ontology.models import NOT_DOCUMENTED, ProcedureParameter
from fabric_mcp.tools.models import ProcedureOutput, ResultSet
from fabric_mcp.tools.values import json_rows

_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_TYPE = re.compile(r"^\s*([a-z0-9]+)\s*(?:\(\s*(max|\d+)\s*(?:,\s*(\d+)\s*)?\))?\s*$", re.I)


class ParameterError(ValueError):
    pass


def _quote_object(name: str) -> str:
    parts = name.split(".")
    if len(parts) != 2 or not all(_IDENT.match(p) for p in parts):
        raise ParameterError(f"procedure name {name!r} is not a plain schema.name identifier")
    return ".".join(f"[{p}]" for p in parts)


def convert(param: ProcedureParameter, value: Any) -> Any:
    """Convert one value to the parameter's declared SQL type; raise ParameterError when it does not fit."""
    m = _TYPE.match(param.type)
    if not m:
        raise ParameterError(f"{param.name}: declared type {param.type!r} is not supported")
    base, size, scale = m.group(1).lower(), m.group(2), m.group(3)
    if value is None:
        return None
    if base in ("char", "varchar", "nchar", "nvarchar"):
        if not isinstance(value, (str, int)) or isinstance(value, bool):
            raise ParameterError(f"{param.name}: expected text")
        text = str(value)
        if size and size.lower() != "max" and len(text) > int(size):
            raise ParameterError(f"{param.name}: at most {size} characters")
        return text
    if base in ("int", "bigint", "smallint", "tinyint"):
        if isinstance(value, bool) or not (isinstance(value, int) or (isinstance(value, str) and re.fullmatch(r"-?\d+", value.strip()))):
            raise ParameterError(f"{param.name}: expected a whole number")
        n = int(value)
        bounds = {"tinyint": (0, 255), "smallint": (-2**15, 2**15 - 1), "int": (-2**31, 2**31 - 1),
                  "bigint": (-2**63, 2**63 - 1)}[base]
        if not bounds[0] <= n <= bounds[1]:
            raise ParameterError(f"{param.name}: out of range for {base}")
        return n
    if base in ("decimal", "numeric", "money"):
        if isinstance(value, bool):
            raise ParameterError(f"{param.name}: expected a number")
        try:
            d = Decimal(str(value).strip())
        except InvalidOperation:
            raise ParameterError(f"{param.name}: expected a number") from None
        if not d.is_finite():
            raise ParameterError(f"{param.name}: expected a finite number")
        precision, digits = (int(size), int(scale or 0)) if size else ((19, 4) if base == "money" else (18, 0))
        exponent = d.as_tuple().exponent
        if isinstance(exponent, int) and -exponent > digits:
            raise ParameterError(f"{param.name}: at most {digits} decimal places")
        if abs(d) >= Decimal(10) ** (precision - digits):
            raise ParameterError(f"{param.name}: too large for {param.type}")
        return d
    if base in ("float", "real"):
        if isinstance(value, bool):
            raise ParameterError(f"{param.name}: expected a number")
        try:
            return float(value)
        except (TypeError, ValueError):
            raise ParameterError(f"{param.name}: expected a number") from None
    if base == "bit":
        if value in (True, False, 0, 1, "0", "1", "true", "false"):
            return value in (True, 1, "1", "true")
        raise ParameterError(f"{param.name}: expected true/false")
    if base == "date":
        try:
            return date.fromisoformat(str(value))
        except ValueError:
            raise ParameterError(f"{param.name}: expected a date (YYYY-MM-DD)") from None
    if base in ("datetime", "datetime2", "smalldatetime"):
        try:
            return datetime.fromisoformat(str(value))
        except ValueError:
            raise ParameterError(f"{param.name}: expected a date and time (ISO 8601)") from None
    raise ParameterError(f"{param.name}: declared type {param.type!r} is not supported")


def _run(engine, statement: str, values: list[Any], timeout_s: int, cap: int) -> list[ResultSet]:
    raw = engine.raw_connection()
    try:
        raw.timeout = timeout_s  # pyodbc query timeout
        cur = raw.cursor()
        cur.execute(statement, values)
        sets: list[ResultSet] = []
        while True:
            if cur.description:
                columns = [d[0] for d in cur.description]
                rows = cur.fetchmany(cap + 1)
                sets.append(ResultSet(columns=columns, rows=json_rows(rows[:cap]), row_count=min(len(rows), cap),
                                      truncated=len(rows) > cap))
            if not cur.nextset():
                break
        return sets
    finally:
        try:
            raw.rollback()  # nothing a procedure did is kept
        finally:
            raw.close()


def execute_documented_procedure(procedure: str, params: dict[str, Any], *, settings: Settings, onto: Ontology,
                                 engine=None) -> ProcedureOutput:
    mode = settings.data_mode
    proc = onto.canonical_object(procedure) if procedure else None
    if proc is None or proc not in onto.procedure_objects:
        return ProcedureOutput(status="not_documented", procedure=procedure, data_mode=mode,
                               message=f"{NOT_DOCUMENTED}: procedure {procedure!r} is not in the ontology")
    if not settings.procedures_available:
        return ProcedureOutput(status="unavailable_locally", procedure=proc, data_mode=mode,
                               message="UNAVAILABLE_LOCALLY: documented procedures run only against Fabric (APP_ENV=azure)")
    sig = onto.procedure_signatures.procedures.get(proc)
    if sig is None or proc not in onto.executable_procedures:
        return ProcedureOutput(status="not_documented", procedure=proc, data_mode=mode,
                               message=f"{NOT_DOCUMENTED}: the parameters of {proc} are not documented "
                                       "(procedure_signatures.yml), so it cannot be run")
    if any(p.direction != "in" for p in sig.parameters):
        return ProcedureOutput(status="not_documented", procedure=proc, data_mode=mode,
                               message=f"{proc} has output parameters, which this tool does not support")

    by_name = {p.name.lower(): p for p in sig.parameters}
    given = {k.lstrip("@").lower(): v for k, v in (params or {}).items()}
    unknown = sorted(k for k in params or {} if k.lstrip("@").lower() not in by_name)
    missing = [p.name for p in sig.parameters if p.name.lower() not in given]
    if unknown or missing:
        return ProcedureOutput(status="invalid_parameters", procedure=proc, data_mode=mode, unknown=unknown,
                               missing=missing, message="parameters must be exactly the documented ones")
    try:
        values = [convert(p, given[p.name.lower()]) for p in sig.parameters]
        for p in sig.parameters:
            if not _IDENT.match(p.name):
                raise ParameterError(f"documented parameter name {p.name!r} is not a plain identifier")
        args = ", ".join(f"@{p.name} = ?" for p in sig.parameters)
        statement = f"SET NOCOUNT ON; EXEC {_quote_object(proc)}" + (f" {args}" if args else "")
    except ParameterError as exc:
        return ProcedureOutput(status="invalid_parameters", procedure=proc, data_mode=mode, message=str(exc))

    if engine is None:
        from fabric_mcp.sql.engine import gold_engine

        engine = gold_engine(settings)
    started = time.monotonic()
    try:
        sets = _run(engine, statement, values, settings.QUERY_TIMEOUT_S, settings.QUERY_ROW_CAP)
    except Exception as exc:  # noqa: BLE001 - driver errors differ; report a status, keep details in the log
        status = "timeout" if "timeout" in str(exc).lower() else "error"
        return ProcedureOutput(status=status, procedure=proc, data_mode=mode,
                               message=f"{proc} failed: {type(exc).__name__}: {exc}"[:500])
    return ProcedureOutput(status="ok", procedure=proc, data_mode=mode, result_sets=sets,
                           elapsed_ms=int((time.monotonic() - started) * 1000))
