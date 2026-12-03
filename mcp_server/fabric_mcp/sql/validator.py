"""AST-based validation of generated T-SQL (plan.md §8). Every query passes ``validate_sql`` before it runs.

Parsing uses ``sqlglot`` (read="tsql") and its scope analysis, never regex. Hard errors block execution
(the workflow sends them to the correction step); warnings are surfaced in the grounding trace.

Hard errors
  PARSE_ERROR, MULTIPLE_STATEMENTS, NOT_SELECT, FORBIDDEN_STATEMENT, SELECT_INTO, TEMP_OBJECT,
  FORBIDDEN_FUNCTION                     - read-only, single SELECT / WITH ... SELECT (SEC-09)
  UNQUALIFIED_OBJECT, CROSS_DATABASE, OBJECT_NOT_ALLOWED, OBJECT_CASE_MISMATCH, PROCEDURE_AS_TABLE
                                         - every table/view is schema-qualified and in object_allowlist
  VIEW_NOT_QUERYABLE                     - a view without documented columns (overlay missing)
  UNQUALIFIED_COLUMN, COLUMN_NOT_ALLOWED, UNKNOWN_ALIAS, UNKNOWN_DERIVED_COLUMN, STAR_NOT_ALLOWED
                                         - every column is qualified and in column_allowlist[object]
  AGREEMENT_ITEM_WITHOUT_CONDITION_TYPE  - fact_agreement_item needs a CONDITION_TYPE predicate
  CLAIM_NET_PRICE_AS_AGREEMENT_PRICE     - rule AGREEMENT_PRICE
  AGGREGATE_IN_WHERE                     - e.g. a literal copy of the last_12_months_revenue filter (OI-05)
Warnings
  IS_CURRENT_NOT_FILTERED, CATEGORY_C_NOT_EXCLUDED, CATEGORY_C_NULLS_DROPPED, POSTING_STATUS_NOT_FILTERED,
  DELETED_ITEMS_NOT_EXCLUDED, GETDATE_WINDOW, KEY_TYPE_MISMATCH
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Literal

import sqlglot
from sqlglot import exp
from sqlglot.errors import ParseError, TokenError
from sqlglot.optimizer.scope import Scope, traverse_scope

from fabric_mcp.ontology.loader import Ontology

Severity = Literal["error", "warning"]

_FORBIDDEN_NODES: tuple[type[exp.Expression], ...] = tuple(
    getattr(exp, name)
    for name in ("Insert", "Update", "Delete", "Merge", "Create", "Drop", "Alter", "TruncateTable",
                 "Command", "Execute", "Grant", "Revoke", "Transaction", "Commit", "Rollback", "Set", "Use", "Copy")
    if hasattr(exp, name)
)
_FORBIDDEN_FUNCTIONS = {"OPENROWSET", "OPENQUERY", "OPENDATASOURCE", "OPENXML"}
_NOW_NODES = (exp.CurrentTimestamp, exp.CurrentDate, exp.CurrentDatetime, exp.CurrentTime)
_NOW_FUNCTIONS = {"GETDATE", "GETUTCDATE", "SYSDATETIME", "SYSUTCDATETIME", "SYSDATETIMEOFFSET", "CURRENT_TIMESTAMP"}
_AGREEMENT_PRICE_ALIAS = re.compile(r"agreement|contract", re.I)

AGREEMENT_ITEM = "dbo.fact_agreement_item"
CLAIMS = "dbo.fact_claims"


@dataclass(frozen=True, slots=True)
class Issue:
    code: str
    severity: Severity
    message: str

    def as_dict(self) -> dict[str, str]:
        return {"code": self.code, "severity": self.severity, "message": self.message}


@dataclass(frozen=True)
class ValidationContext:
    """What the question asked for, where it changes a lint (filled by the workflow from grounding)."""

    history_requested: bool = False  # suppresses IS_CURRENT_NOT_FILTERED
    calendar_window_requested: bool = False  # suppresses GETDATE_WINDOW (user asked for calendar time)
    agreement_price_requested: bool = False  # any CLAIM_NET_PRICE use is then an error


@dataclass(frozen=True)
class ValidationResult:
    sql: str
    errors: tuple[Issue, ...]
    warnings: tuple[Issue, ...]
    objects: frozenset[str] = frozenset()
    columns: frozenset[tuple[str, str]] = frozenset()
    expression: exp.Expression | None = field(default=None, compare=False, repr=False)

    @property
    def ok(self) -> bool:
        return not self.errors

    def codes(self, severity: Severity | None = None) -> list[str]:
        issues = self.errors + self.warnings if severity is None else (self.errors if severity == "error" else self.warnings)
        return [i.code for i in issues]

    def as_dict(self) -> dict[str, object]:
        """Shape used by the MCP tool ``validate_sql`` (plan.md §10)."""
        return {
            "errors": [i.as_dict() for i in self.errors],
            "warnings": [i.as_dict() for i in self.warnings],
            "objects": sorted(self.objects),
            "columns": sorted(f"{o}.{c}" for o, c in self.columns),
        }


# --------------------------------------------------------------------------- column resolution


@dataclass(frozen=True, slots=True)
class _Instance:
    """One use of a base table in one scope (e.g. ``dbo.fact_claims AS c``)."""

    scope_id: int
    alias: str
    obj: str


class _Analysis:
    def __init__(self, onto: Ontology) -> None:
        self.onto = onto
        self.errors: list[Issue] = []
        self.warnings: list[Issue] = []
        self.instances: list[_Instance] = []
        self.column_instance: dict[int, _Instance] = {}  # id(Column node) -> instance
        self.objects: set[str] = set()
        self.columns: set[tuple[str, str]] = set()
        self._seen: set[tuple[str, str]] = set()

    def error(self, code: str, message: str) -> None:
        if (code, message) not in self._seen:
            self._seen.add((code, message))
            self.errors.append(Issue(code, "error", message))

    def warn(self, code: str, message: str) -> None:
        if (code, message) not in self._seen:
            self._seen.add((code, message))
            self.warnings.append(Issue(code, "warning", message))

    # -- objects ---------------------------------------------------------------

    def check_table(self, table: exp.Table) -> str | None:
        """Validate a FROM/JOIN table. Returns the documented object name when it is usable."""
        if not isinstance(table.this, exp.Identifier):
            self.error("FORBIDDEN_FUNCTION", f"table-valued expression is not allowed: {table.sql(dialect='tsql')}")
            return None
        name, db, catalog = table.name, table.db, table.catalog
        if catalog:
            self.error("CROSS_DATABASE", f"cross-database reference is not allowed: {table.sql(dialect='tsql')}")
            return None
        if not db:
            self.error("UNQUALIFIED_OBJECT", f"object {name!r} must be schema-qualified (e.g. dbo.{name})")
            return None
        full = f"{db}.{name}"
        onto = self.onto
        if full in onto.procedure_objects:
            self.error("PROCEDURE_AS_TABLE", f"{full} is a stored procedure, not a table or view")
            return None
        if full in onto.view_objects and full not in onto.queryable_views:
            self.error("VIEW_NOT_QUERYABLE",
                       f"{full} has no documented column list (view_columns overlay missing); use the documented base tables")
            return None
        if full in onto.object_allowlist:
            self.objects.add(full)
            return full
        canonical = onto.canonical_object(full)
        if canonical and canonical in onto.object_allowlist:
            self.error("OBJECT_CASE_MISMATCH", f"{full} is documented as {canonical} (names are case-sensitive in Fabric)")
        else:
            self.error("OBJECT_NOT_ALLOWED", f"{full} is not a documented table or view (NOT_DOCUMENTED)")
        return None

    # -- columns ---------------------------------------------------------------

    def resolve_source(self, scope: Scope, qualifier: str) -> tuple[Scope, exp.Table | Scope] | None:
        s: Scope | None = scope
        while s is not None:
            if qualifier in s.sources:
                return s, s.sources[qualifier]
            s = s.parent
        return None

    def check_column(self, scope: Scope, col: exp.Column, table_objects: dict[tuple[int, str], str]) -> None:
        name = col.name
        if isinstance(col.this, exp.Star):
            self.error("STAR_NOT_ALLOWED", f"{col.sql(dialect='tsql')}: list the documented columns explicitly")
            return
        qualifier = col.table
        if not qualifier:
            self.error("UNQUALIFIED_COLUMN", f"column {name!r} must be qualified with its table alias")
            return
        found = self.resolve_source(scope, qualifier)
        if found is None:
            self.error("UNKNOWN_ALIAS", f"{qualifier}.{name}: alias {qualifier!r} is not defined")
            return
        owner, source = found
        if isinstance(source, Scope):
            outputs = source.expression.named_selects if isinstance(source.expression, exp.Query) else []
            if "*" not in outputs and name not in outputs:
                self.error("UNKNOWN_DERIVED_COLUMN", f"{qualifier}.{name}: {qualifier!r} has no output column {name!r}")
            return
        obj = table_objects.get((id(owner), qualifier))
        if obj is None:
            return  # the table itself was rejected; that error is already reported
        allowed = self.onto.column_allowlist.get(obj, frozenset())
        if name not in allowed:
            hint = next((c for c in allowed if c.lower() == name.lower()), None)
            extra = f" (documented as {hint})" if hint else ""
            self.error("COLUMN_NOT_ALLOWED", f"{obj}.{name} is not a documented column{extra}")
            return
        inst = _Instance(id(owner), qualifier, obj)
        self.column_instance[id(col)] = inst
        self.columns.add((obj, name))


# --------------------------------------------------------------------------- predicate helpers


def _unwrap(node: exp.Expression) -> exp.Expression:
    while isinstance(node, (exp.Paren, exp.Coalesce, exp.Trim, exp.Upper, exp.Lower, exp.Cast)) and node.this is not None:
        node = node.this
    return node


def _is_literal(node: exp.Expression) -> bool:
    node = node.unnest() if isinstance(node, exp.Paren) else node
    return isinstance(node, (exp.Literal, exp.Null)) or (isinstance(node, exp.Neg) and isinstance(node.this, exp.Literal))


def _literal_values(node: exp.Expression) -> list[str]:
    if isinstance(node, exp.Literal):
        return [node.name]
    if isinstance(node, exp.Tuple):
        return [e.name for e in node.expressions if isinstance(e, exp.Literal)]
    return []


def _comparisons(stmt: exp.Expression):
    """(operator node, column side, other side) for every binary comparison and IN predicate."""
    for node in stmt.find_all(exp.EQ, exp.NEQ, exp.In, exp.Is, exp.GT, exp.GTE, exp.LT, exp.LTE):
        if isinstance(node, exp.In):
            yield node, node.this, exp.Tuple(expressions=list(node.expressions))
            continue
        left, right = node.this, node.expression
        yield node, left, right
        yield node, right, left


def _negated(node: exp.Expression) -> bool:
    parent = node.parent
    while isinstance(parent, exp.Paren):
        parent = parent.parent
    return isinstance(parent, exp.Not)


class _Lints:
    def __init__(self, a: _Analysis, stmt: exp.Expression, ctx: ValidationContext) -> None:
        self.a, self.stmt, self.ctx = a, stmt, ctx

    def instance_of(self, node: exp.Expression) -> _Instance | None:
        inner = _unwrap(node)
        return self.a.column_instance.get(id(inner)) if isinstance(inner, exp.Column) else None

    def predicates_on(self, inst: _Instance, column: str):
        for op, side, other in _comparisons(self.stmt):
            inner = _unwrap(side)
            if isinstance(inner, exp.Column) and inner.name == column and self.instance_of(side) == inst:
                yield op, side, other

    def has_literal_predicate(self, inst: _Instance, column: str, values: set[str] | None = None,
                              ops: tuple[type, ...] = (exp.EQ, exp.In)) -> bool:
        for op, _, other in self.predicates_on(inst, column):
            if isinstance(op, ops) and not _negated(op) and _literal_values(other):
                if values is None or set(_literal_values(other)) <= values:
                    return True
        return False

    def run(self) -> None:
        a, onto = self.a, self.a.onto
        instances = sorted(set(self.a.column_instance.values()) | set(a.instances), key=lambda i: (i.obj, i.alias, i.scope_id))

        for inst in instances:
            ent = onto.entity_by_object.get(inst.obj)
            label = f"{inst.obj} AS {inst.alias}"
            if inst.obj == AGREEMENT_ITEM:
                if not self.has_literal_predicate(inst, "CONDITION_TYPE"):
                    a.error("AGREEMENT_ITEM_WITHOUT_CONDITION_TYPE",
                            f"{label}: filter CONDITION_TYPE (its meaning depends on the condition type, e.g. 'ZBPR')")
                if not any(True for _ in self.predicates_on(inst, "AGREEMENT_DEL_IND")):
                    a.warn("DELETED_ITEMS_NOT_EXCLUDED", f"{label}: add ISNULL(AGREEMENT_DEL_IND,'') <> 'X' for active items")
            if ent is not None and "IS_CURRENT" in ent.columns and not self.ctx.history_requested:
                if not self.has_literal_predicate(inst, "IS_CURRENT", {"Y"}):
                    a.warn("IS_CURRENT_NOT_FILTERED", f"{label}: add IS_CURRENT = 'Y' unless history was requested")

        # CLAIM_NET_PRICE is never the agreement price (rule AGREEMENT_PRICE).
        for col in self.stmt.find_all(exp.Column):
            inst = self.a.column_instance.get(id(col))
            if inst is None or inst.obj != CLAIMS or col.name != "CLAIM_NET_PRICE":
                continue
            alias = col.find_ancestor(exp.Alias)
            if self.ctx.agreement_price_requested or (alias is not None and _AGREEMENT_PRICE_ALIAS.search(alias.alias or "")):
                a.error("CLAIM_NET_PRICE_AS_AGREEMENT_PRICE",
                        "CLAIM_NET_PRICE is not the agreement price; use fact_agreement_item.AGREEMENT_DERIVED_EA_AMOUNT with CONDITION_TYPE = 'ZBPR'")

        # Claims revenue filters (rules CLAIMS_REVENUE, CLAIM_CATEGORY_C, POSTED_CLAIMS).
        revenue_instances = {
            self.a.column_instance[id(c)]
            for agg in self.stmt.find_all(exp.AggFunc)
            for c in agg.find_all(exp.Column)
            if id(c) in self.a.column_instance and c.name == "CLAIM_SUB_TOTAL_2" and self.a.column_instance[id(c)].obj == CLAIMS
        }
        for inst in sorted(revenue_instances, key=lambda i: (i.alias, i.scope_id)):
            label = f"{inst.obj} AS {inst.alias}"
            category = [(op, side) for op, side, other in self.predicates_on(inst, "CLAIM_CATEGORY")
                        if "C" in _literal_values(other) and (isinstance(op, exp.NEQ) or (isinstance(op, (exp.In, exp.EQ)) and _negated(op)))]
            if not category:
                a.warn("CATEGORY_C_NOT_EXCLUDED", f"{label}: revenue should exclude category C: ISNULL(CLAIM_CATEGORY,'') <> 'C'")
            elif not any(isinstance(side, exp.Coalesce) or isinstance(side.unnest() if isinstance(side, exp.Paren) else side, exp.Coalesce)
                         for _, side in category):
                a.warn("CATEGORY_C_NULLS_DROPPED", f"{label}: CLAIM_CATEGORY <> 'C' drops NULL categories; use ISNULL(CLAIM_CATEGORY,'') <> 'C'")
            if not self.has_literal_predicate(inst, "CLAIM_POSTING_STATUS", {"2"}):
                a.warn("POSTING_STATUS_NOT_FILTERED", f"{label}: posted actuals use CLAIM_POSTING_STATUS = '2'")

        # GETDATE() windows over claims (rule LATEST_DATA_ANCHOR).
        uses_now = any(True for _ in self.stmt.find_all(*_NOW_NODES)) or any(
            isinstance(f, exp.Anonymous) and f.name.upper() in _NOW_FUNCTIONS for f in self.stmt.find_all(exp.Anonymous))
        if uses_now and CLAIMS in a.objects and not self.ctx.calendar_window_requested:
            a.warn("GETDATE_WINDOW", "claims windows anchor on MAX(CLAIM_PRICING_DT), not GETDATE(), because claim data lags")

        # Key joins across differently typed columns (rule LOGICAL_KEYS, OI-06).
        for op in self.stmt.find_all(exp.EQ):
            left, right = op.this, op.expression
            li, ri = self.instance_of(left), self.instance_of(right)
            if li is None or ri is None:
                continue
            lc, rc = _unwrap(left).name, _unwrap(right).name
            lt, rt = onto.column_types[li.obj].get(lc), onto.column_types[ri.obj].get(rc)
            if lt and rt and lt.replace(" ", "").lower() != rt.replace(" ", "").lower():
                a.warn("KEY_TYPE_MISMATCH", f"{li.obj}.{lc} ({lt}) = {ri.obj}.{rc} ({rt}): documented types differ; "
                                            "normalize only if the documented view/join does (LOGICAL_KEYS)")


# --------------------------------------------------------------------------- entry points


def _structural_errors(stmt: exp.Expression, a: _Analysis) -> None:
    for node in stmt.walk():
        if isinstance(node, _FORBIDDEN_NODES):
            a.error("FORBIDDEN_STATEMENT", f"{type(node).__name__.upper()} is not allowed: only read-only SELECT queries run")
        elif isinstance(node, exp.Into):
            a.error("SELECT_INTO", "SELECT ... INTO is not allowed (read-only)")
        elif isinstance(node, exp.Table) and isinstance(node.this, exp.Identifier) and (
                node.this.args.get("temporary") or node.this.args.get("global_") or node.name.startswith(("#", "@"))):
            a.error("TEMP_OBJECT", f"temporary objects and table variables are not allowed: {node.sql(dialect='tsql')}")
        elif isinstance(node, exp.Parameter) and node.find_ancestor(exp.From, exp.Join) is not None:
            a.error("TEMP_OBJECT", f"table variables are not allowed: {node.sql(dialect='tsql')}")
        elif isinstance(node, (exp.Anonymous, exp.Func)):
            fname = (node.name if isinstance(node, exp.Anonymous) else node.sql_name()).upper()
            if fname in _FORBIDDEN_FUNCTIONS or fname.startswith(("XP_", "SP_")):
                a.error("FORBIDDEN_FUNCTION", f"{fname} is not allowed")


def _aggregate_in_where(stmt: exp.Expression, a: _Analysis) -> None:
    for where in stmt.find_all(exp.Where):
        owner = where.parent
        for agg in where.find_all(exp.AggFunc):
            if agg.find_ancestor(exp.Select) is owner:
                a.error("AGGREGATE_IN_WHERE",
                        f"aggregate {agg.sql(dialect='tsql')} in WHERE: compute it first (e.g. an anchor CTE), then filter")


def validate_sql(sql: str, onto: Ontology, ctx: ValidationContext | None = None) -> ValidationResult:
    """Validate one T-SQL statement against the ontology. Never executes anything."""
    ctx = ctx or ValidationContext()
    a = _Analysis(onto)

    def result(stmt: exp.Expression | None = None) -> ValidationResult:
        return ValidationResult(sql, tuple(a.errors), tuple(a.warnings), frozenset(a.objects), frozenset(a.columns), stmt)

    try:
        statements = [s for s in sqlglot.parse(sql, read="tsql") if s is not None]
    except (ParseError, TokenError) as exc:
        a.error("PARSE_ERROR", f"not valid T-SQL: {str(exc).splitlines()[0][:200]}")
        return result()
    if len(statements) != 1:
        a.error("MULTIPLE_STATEMENTS" if statements else "PARSE_ERROR",
                f"exactly one statement is allowed, got {len(statements)}")
        for s in statements:
            _structural_errors(s, a)
        return result()
    stmt = statements[0]
    if not isinstance(stmt, exp.Query):
        a.error("NOT_SELECT", f"only SELECT / WITH ... SELECT is allowed, got {type(stmt).__name__.upper()}")
        _structural_errors(stmt, a)
        return result()
    _structural_errors(stmt, a)
    if a.errors:
        return result(stmt)

    try:
        scopes = list(traverse_scope(stmt))
    except Exception as exc:  # sqlglot raises plain errors for unresolvable scopes
        a.error("PARSE_ERROR", f"cannot analyse query structure: {exc}")
        return result(stmt)

    table_objects: dict[tuple[int, str], str] = {}
    for scope in scopes:
        for alias, source in scope.sources.items():
            if isinstance(source, exp.Table):
                obj = a.check_table(source)
                if obj is not None:
                    table_objects[(id(scope), alias)] = obj
                    a.instances.append(_Instance(id(scope), alias, obj))
    for scope in scopes:
        for col in scope.columns:
            a.check_column(scope, col, table_objects)
        for star in scope.expression.find_all(exp.Star):
            if star.find_ancestor(exp.Select) is scope.expression and not isinstance(star.parent, exp.Count):
                a.error("STAR_NOT_ALLOWED", "SELECT * is not allowed: list the documented columns explicitly")

    _aggregate_in_where(stmt, a)
    _Lints(a, stmt, ctx).run()
    return result(stmt)


def apply_row_cap(stmt: exp.Expression, cap: int) -> exp.Expression:
    """Return a copy of a validated query whose outermost result has at most ``cap`` rows (TOP)."""
    stmt = stmt.copy()
    if isinstance(stmt, exp.Select):
        limit = stmt.args.get("limit")
        current = limit.expression if isinstance(limit, exp.Limit) else None
        if isinstance(current, exp.Literal) and current.is_int and int(current.name) <= cap:
            return stmt
        return stmt.limit(cap, copy=False)
    with_ = stmt.args.get("with_")
    if with_ is not None:  # keep the CTEs at the top level when wrapping a set operation
        stmt.set("with_", None)
    wrapped = exp.select("*").from_(stmt.subquery("capped")).limit(cap)
    if with_ is not None:
        wrapped.set("with_", with_)
    return wrapped
