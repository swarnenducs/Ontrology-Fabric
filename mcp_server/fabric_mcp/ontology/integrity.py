"""Ontology integrity checks (plan.md §4.2) plus the structural checks that surface plan.md §13 issues.

Checks (``Finding.check``):
  join_columns        §4.2 #1  every column in relationships, canonical paths, condition types and
                               default filters exists on the entity it names
  object_references   §4.2 #2  every view/procedure/table named in metrics, examples, semantic rules,
                               ambiguity rules and relationship evidence is documented
  referenced_columns  §4.2 #3  every column named in metrics, examples and rules exists on its entity
                               (or, for views/procedures, in the overlays)
  name_collisions     §4.2 #4  no case-insensitive object/column collisions (SQLite is case-insensitive);
                               near-duplicate names are reported too
  structure                    untyped key columns, SCD tables without a default filter, aggregates in
                               row filters, key type mismatches on documented joins, duplicate names
  overlay_coverage             views without documented columns, procedures without signatures, and
                               overlay/mirror entries that name objects the ontology does not document

Every finding must be fixed or covered by a waiver in ontology/waivers.yml. A waiver pattern that no
longer matches anything is reported as stale, so waivers cannot outlive the issue they describe.
"""
from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from fnmatch import fnmatchcase

from fabric_mcp.ontology.conditions import (
    ColumnEq,
    ConditionParseError,
    ParsedCondition,
    parse_column_ref,
    parse_condition,
)
from fabric_mcp.ontology.models import (
    Entity,
    LocalMirrorOverlay,
    OntologyBody,
    ProcedureSignaturesOverlay,
    ViewColumnsOverlay,
    Waiver,
    split_qualified,
)


@dataclass(frozen=True, order=True)
class Finding:
    check: str
    code: str
    subject: str
    where: str = field(compare=False)
    message: str = field(compare=False)

    def __str__(self) -> str:
        return f"[{self.check}/{self.code}] {self.subject} @ {self.where}: {self.message}"


@dataclass(frozen=True)
class StaleWaiver:
    waiver_id: str
    check: str
    code: str
    subject: str

    def __str__(self) -> str:
        return f"waiver {self.waiver_id}: pattern {self.check}/{self.code}/{self.subject!r} matches no finding"


@dataclass(frozen=True)
class IntegrityReport:
    findings: tuple[Finding, ...]
    waived: tuple[tuple[Finding, str], ...]
    unwaived: tuple[Finding, ...]
    stale_waivers: tuple[StaleWaiver, ...]

    @property
    def ok(self) -> bool:
        return not self.unwaived and not self.stale_waivers

    def summary(self) -> str:
        lines = [
            f"{len(self.findings)} findings, {len(self.waived)} waived, {len(self.unwaived)} unwaived, "
            f"{len(self.stale_waivers)} stale waivers"
        ]
        lines += [f"  UNWAIVED {f}" for f in self.unwaived]
        lines += [f"  STALE    {s}" for s in self.stale_waivers]
        return "\n".join(lines)


# --------------------------------------------------------------------------- shared lookups

# SQL function names that look like column tokens (upper case with an underscore).
_SQL_FUNCTION_TOKENS = frozenset({"TRY_CAST", "TRY_CONVERT", "PERCENTILE_CONT", "PERCENTILE_DISC", "ROW_NUMBER", "DENSE_RANK"})
_AGGREGATE = re.compile(r"\b(SUM|MAX|MIN|AVG|COUNT)\s*\(", re.I)
_STRING_LITERAL = re.compile(r"'[^']*'")
_COLUMN_TOKEN = re.compile(r"(?<![\w.])[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+(?![\w.])")
_SCHEMA_OBJECT = re.compile(r"(?<![\w.])(dbo|ml_pricing)\.([A-Za-z_][A-Za-z0-9_]*)")
_BARE_VIEW_OR_PROC = re.compile(r"(?<![\w.])((?:vw|VW|usp)_[A-Za-z0-9_]+)")
_BARE_TABLE = re.compile(r"(?<![\w.])((?:dim|fact|gld)_[a-z0-9_]+)(?![A-Za-z0-9_])")
_TYPE = re.compile(r"^\s*([A-Za-z]+)\s*(?:\(([^)]*)\))?\s*$")


class _Index:
    """Name lookups shared by the checks."""

    def __init__(self, body: OntologyBody) -> None:
        self.body = body
        self.entities: dict[str, Entity] = {e.name: e for e in body.entities}
        self.by_table: dict[str, Entity] = {e.table_name: e for e in body.entities}
        self.by_table_object: dict[str, Entity] = {e.object_name: e for e in body.entities}
        self.views: list[str] = [v.view for _, v in body.all_views]
        self.procedures: list[str] = [p.procedure for p in body.stored_procedures]
        self.tables: list[str] = [e.table_name for e in body.entities]
        self.all_objects: set[str] = set(self.views) | set(self.procedures) | set(self.tables)
        self.objects_by_lower: dict[str, set[str]] = defaultdict(set)
        for name in self.all_objects:
            self.objects_by_lower[name.lower()].add(name)
        self.bare_names: dict[str, set[str]] = defaultdict(set)
        for name in self.all_objects:
            self.bare_names[split_qualified(name)[1]].add(name)

    def resolve(self, qualifier: str) -> str | None:
        if qualifier in self.entities:
            return qualifier
        if qualifier in self.by_table:
            return self.by_table[qualifier].name
        if qualifier in self.by_table_object:
            return self.by_table_object[qualifier].name
        return None

    def has_column(self, entity: str, column: str) -> bool:
        return column in self.entities[entity].columns

    def column_type(self, entity: str, column: str) -> str | None:
        attr = self.entities[entity].columns.get(column)
        return attr.type if attr else None


def _strip_literals(text: str) -> str:
    return _STRING_LITERAL.sub("''", text)


def _lhs(rule: str) -> str:
    """For 'condition => label' lines, only the condition can name columns."""
    return rule.split("=>", 1)[0]


# --------------------------------------------------------------------------- check 1: join columns


def _check_parsed(idx: _Index, parsed: ParsedCondition, where: str, out: list[Finding]) -> None:
    for ref in parsed.refs:
        if ref.entity is None:
            out.append(Finding("join_columns", "unknown_entity", ref.qualifier or "?", where,
                               f"{ref.qualifier!r} is not a documented entity or table"))
        elif not idx.has_column(ref.entity, ref.column):
            out.append(Finding("join_columns", "unknown_column", f"{ref.entity}.{ref.column}", where,
                               f"{ref.column} is not a documented attribute of {ref.entity}"))


def _parse_into(idx: _Index, text: str, where: str, out: list[Finding], default_entity: str | None = None) -> ParsedCondition | None:
    try:
        parsed = parse_condition(text, idx.resolve, default_entity)
    except ConditionParseError as exc:
        out.append(Finding("join_columns", "unparseable_condition", text, where, str(exc)))
        return None
    _check_parsed(idx, parsed, where, out)
    return parsed


def check_join_columns(idx: _Index) -> list[Finding]:
    out: list[Finding] = []
    body = idx.body
    for rel in body.relationships:
        base = f"relationships.{rel.name}"
        for side in (rel.source_entity, rel.target_entity):
            if side not in idx.entities:
                out.append(Finding("join_columns", "unknown_entity", side, base, f"{side!r} is not a documented entity"))
        ends = {rel.source_entity, rel.target_entity}
        for i, text in enumerate(rel.conditions):
            where = f"{base}.join_condition" if rel.join_condition is not None else f"{base}.join_conditions[{i}]"
            parsed = _parse_into(idx, text, where, out)
            if parsed is None:
                continue
            if not parsed.joins:
                out.append(Finding("join_columns", "no_join_predicate", rel.name, where, "join condition has no column = column predicate"))
            for j in parsed.joins:
                if {j.left.entity, j.right.entity} != ends:
                    out.append(Finding("join_columns", "join_entity_mismatch", f"{j.left} = {j.right}", where,
                                       f"does not join {rel.source_entity} to {rel.target_entity}"))
        if rel.filter:
            _parse_into(idx, rel.filter, f"{base}.filter", out)
        if rel.optional_sales_org_condition:
            _parse_into(idx, rel.optional_sales_org_condition, f"{base}.optional_sales_org_condition", out)

    for path in body.canonical_join_paths:
        base = f"canonical_join_paths.{path.name}"
        for i, step in enumerate(path.path):
            _parse_into(idx, step, f"{base}.path[{i}]", out)
        for i, flt in enumerate(path.filters):
            _parse_into(idx, flt, f"{base}.filters[{i}]", out)
        if path.agreement_item_filter:
            _parse_into(idx, path.agreement_item_filter, f"{base}.agreement_item_filter", out, default_entity="AgreementItem")

    for ct in body.condition_types:
        where = f"condition_types.{ct.code}"
        if ct.entity not in idx.entities:
            out.append(Finding("join_columns", "unknown_entity", ct.entity, where, f"{ct.entity!r} is not a documented entity"))
            continue
        for role, col in ct.columns.items():
            if not idx.has_column(ct.entity, col):
                out.append(Finding("join_columns", "unknown_column", f"{ct.entity}.{col}", f"{where}.{role}_column",
                                   f"{col} is not a documented attribute of {ct.entity}"))
        if ct.join_target:
            try:
                ref = parse_column_ref(ct.join_target, idx.resolve)
            except ConditionParseError as exc:
                out.append(Finding("join_columns", "unparseable_condition", ct.join_target, f"{where}.join_target", str(exc)))
            else:
                if ref.entity is None:
                    out.append(Finding("join_columns", "unknown_entity", ref.qualifier or "?", f"{where}.join_target", "unknown table"))
                elif not idx.has_column(ref.entity, ref.column):
                    out.append(Finding("join_columns", "unknown_column", f"{ref.entity}.{ref.column}", f"{where}.join_target",
                                       f"{ref.column} is not a documented attribute of {ref.entity}"))

    for e in body.entities:
        if e.default_filter:
            _parse_into(idx, e.default_filter, f"entities.{e.name}.default_filter", out, default_entity=e.name)
    return out


# --------------------------------------------------------------------------- check 2: object references


def _object_finding(idx: _Index, name: str, where: str, expected: str | None = None) -> Finding | None:
    """Finding for a schema-qualified object name, or None if it is documented (as ``expected`` kind)."""
    kinds = {"view": idx.views, "procedure": idx.procedures, "table": idx.tables}
    pool = kinds[expected] if expected else idx.all_objects
    if name in pool:
        return None
    if expected and name in idx.all_objects:
        return Finding("object_references", "wrong_object_kind", name, where, f"documented, but not as a {expected}")
    variants = idx.objects_by_lower.get(name.lower(), set()) - {name}
    if variants:
        return Finding("object_references", "object_case_mismatch", name, where,
                       f"documented only with different case: {sorted(variants)}")
    return Finding("object_references", "undocumented_object", name, where,
                   f"{name} is not a documented {expected or 'table, view or procedure'}")


def _scan_text_objects(idx: _Index, text: str, where: str, out: list[Finding]) -> None:
    seen: set[str] = set()
    for schema, obj in _SCHEMA_OBJECT.findall(text):
        name = f"{schema}.{obj}"
        # 'dbo.fact_claims.CLAIM_SUB_TOTAL_2' names the table dbo.fact_claims
        if name in seen:
            continue
        seen.add(name)
        if (f := _object_finding(idx, name, where)) is not None:
            out.append(f)
    for bare in _BARE_VIEW_OR_PROC.findall(text) + _BARE_TABLE.findall(text):
        if bare in seen or any(s.endswith("." + bare) for s in seen):
            continue
        seen.add(bare)
        if bare not in idx.bare_names:
            out.append(Finding("object_references", "undocumented_object", bare, where,
                               f"{bare} is not a documented table, view or procedure"))


def check_object_references(idx: _Index) -> list[Finding]:
    out: list[Finding] = []
    body = idx.body
    for m in body.metrics:
        base = f"metrics.{m.name}"
        if m.preferred_view and (f := _object_finding(idx, m.preferred_view, f"{base}.preferred_view", "view")):
            out.append(f)
        for i, v in enumerate(m.curated_views):
            if f := _object_finding(idx, v, f"{base}.curated_views[{i}]", "view"):
                out.append(f)
        if m.source_procedure and (f := _object_finding(idx, m.source_procedure, f"{base}.source_procedure", "procedure")):
            out.append(f)
        for fld in ("formula", "filter", "exclusion", "documented_implementation", "line_value_formula", "safeguard", "semantic_note", "description"):
            if text := getattr(m, fld):
                _scan_text_objects(idx, text, f"{base}.{fld}", out)
        for i, text in enumerate(m.filters):
            _scan_text_objects(idx, text, f"{base}.filters[{i}]", out)

    for i, ex in enumerate(body.natural_language_examples):
        base = f"natural_language_examples[{i}].mapping"
        mp = ex.mapping
        if mp.entity and mp.entity not in idx.entities:
            out.append(Finding("object_references", "undocumented_object", mp.entity, f"{base}.entity", "not a documented entity"))
        if mp.preferred_view and (f := _object_finding(idx, mp.preferred_view, f"{base}.preferred_view", "view")):
            out.append(f)
        if mp.preferred_procedure and (f := _object_finding(idx, mp.preferred_procedure, f"{base}.preferred_procedure", "procedure")):
            out.append(f)

    for r in body.semantic_rules:
        _scan_text_objects(idx, r.rule, f"semantic_rules.{r.id}", out)
    for term, amb in body.ambiguity_resolution.items():
        base = f"ambiguity_resolution.{term}"
        if amb.default:
            _scan_text_objects(idx, amb.default, f"{base}.default", out)
        for tm in [*amb.possible_meanings, *amb.possible_roles]:
            _scan_text_objects(idx, tm.mapping, f"{base}[{tm.term}]", out)
    for rel in body.relationships:
        if rel.evidence_scope:
            _scan_text_objects(idx, rel.evidence_scope, f"relationships.{rel.name}.evidence_scope", out)
    return out


# --------------------------------------------------------------------------- check 3: referenced columns

_QUALIFIED_COLUMN = re.compile(
    r"(?<![\w.])(?:(?:dbo)\.)?((?:dim|fact|gld)_[a-z0-9_]+|[A-Z][a-z]+(?:[A-Z][a-z]+)*)\.([A-Z][A-Z0-9_]*)(?![\w])"
)


def _qualified_refs(idx: _Index, text: str) -> tuple[list[tuple[str | None, str, str]], str]:
    """Return [(entity|None, qualifier, column)] and the text with those references removed."""
    refs: list[tuple[str | None, str, str]] = []

    def repl(m: re.Match[str]) -> str:
        refs.append((idx.resolve(m[1]), m[1], m[2]))
        return " "

    return refs, _QUALIFIED_COLUMN.sub(repl, text)


def _tokens(text: str) -> list[str]:
    return [t for t in _COLUMN_TOKEN.findall(text) if t not in _SQL_FUNCTION_TOKENS]


def _check_text_columns(
    idx: _Index,
    texts: Iterable[tuple[str, str]],
    subject_prefix: str,
    out: list[Finding],
    *,
    scope: set[str] | None = None,
    view_context: bool = False,
    procedure_context: bool = False,
) -> None:
    """Check columns in ``texts`` [(where, text)]. Unqualified tokens resolve within ``scope`` (default:
    the entities named by qualified references in the same texts, else every entity)."""
    stripped = [(w, _strip_literals(t)) for w, t in texts]
    parsed = [(w, *_qualified_refs(idx, t)) for w, t in stripped]
    named_entities = {e for _, refs, _ in parsed for e, _, _ in refs if e}
    search = scope or named_entities or set(idx.entities)
    for where, refs, rest in parsed:
        for entity, qualifier, column in refs:
            if entity is None:
                out.append(Finding("referenced_columns", "unknown_entity", qualifier, where, f"{qualifier!r} is not a documented entity or table"))
            elif not idx.has_column(entity, column):
                out.append(Finding("referenced_columns", "unknown_column", f"{entity}.{column}", where,
                                   f"{column} is not a documented attribute of {entity}"))
        for tok in _tokens(rest):
            if any(idx.has_column(e, tok) for e in search):
                continue
            if procedure_context:
                code, msg = "procedure_io_undocumented", "procedure input/output is not documented (no signature overlay)"
            elif view_context:
                code, msg = "view_column_undocumented", "column exists only in an undocumented view output"
            else:
                code, msg = "unknown_column", f"not a documented attribute of {sorted(search)}"
            out.append(Finding("referenced_columns", code, f"{subject_prefix}.{tok}", where, msg))


def check_referenced_columns(
    idx: _Index, view_columns: ViewColumnsOverlay, procedure_signatures: ProcedureSignaturesOverlay
) -> list[Finding]:
    out: list[Finding] = []
    body = idx.body
    for m in body.metrics:
        base = f"metrics.{m.name}"
        texts: list[tuple[str, str]] = []
        for fld in ("formula", "filter", "exclusion", "documented_implementation", "line_value_formula", "safeguard"):
            if text := getattr(m, fld):
                texts.append((f"{base}.{fld}", text))
        texts += [(f"{base}.filters[{i}]", t) for i, t in enumerate(m.filters)]
        texts += [(f"{base}.status_logic[{i}]", _lhs(t)) for i, t in enumerate(m.status_logic)]
        texts += [(f"{base}.tiers[{i}]", _lhs(t)) for i, t in enumerate(m.tiers)]
        _check_text_columns(idx, texts, m.name, out, view_context=bool(m.views), procedure_context=bool(m.source_procedure) and not m.views)

    for i, ex in enumerate(body.natural_language_examples):
        base = f"natural_language_examples[{i}].mapping"
        mp = ex.mapping
        if mp.entity and mp.entity in idx.entities:
            texts = [(f"{base}.columns", " ".join(mp.output_columns))]
            texts += [(f"{base}.filter", mp.filter)] if mp.filter else []
            texts += [(f"{base}.filters[{j}]", t) for j, t in enumerate(mp.filters)]
            texts += [(f"{base}.metric", mp.metric)] if mp.metric else []
            _check_text_columns(idx, texts, f"example[{i}]", out, scope={mp.entity})
        if mp.preferred_view and mp.preferred_view in idx.views:
            documented = {c.name for c in view_columns.views[mp.preferred_view].columns} if mp.preferred_view in view_columns.views else set()
            for col in mp.output_columns:
                if col not in documented:
                    out.append(Finding("referenced_columns", "view_column_undocumented", f"{mp.preferred_view}.{col}",
                                       base, "view column is not in view_columns.yml"))
        if mp.preferred_procedure and mp.preferred_procedure in idx.procedures:
            sig = procedure_signatures.procedures.get(mp.preferred_procedure)
            params = {p.name for p in sig.parameters} if sig else set()
            outputs = {c.name for rs in sig.result_sets for c in rs} if sig else set()
            for col in mp.inputs:
                if col not in params:
                    out.append(Finding("referenced_columns", "procedure_io_undocumented", f"{mp.preferred_procedure}.{col}",
                                       f"{base}.inputs", "parameter is not in procedure_signatures.yml"))
            for col in mp.outputs:
                if col not in outputs:
                    out.append(Finding("referenced_columns", "procedure_io_undocumented", f"{mp.preferred_procedure}.{col}",
                                       f"{base}.outputs", "result column is not in procedure_signatures.yml"))

    for r in body.semantic_rules:
        _check_text_columns(idx, [(f"semantic_rules.{r.id}", r.rule)], f"rule:{r.id}", out, scope=set(idx.entities))
    for term, amb in body.ambiguity_resolution.items():
        base = f"ambiguity_resolution.{term}"
        texts = [(f"{base}.default", amb.default)] if amb.default else []
        texts += [(f"{base}[{tm.term}]", tm.mapping) for tm in [*amb.possible_meanings, *amb.possible_roles]]
        _check_text_columns(idx, texts, f"ambiguity:{term}", out, scope=set(idx.entities))
    return out


# --------------------------------------------------------------------------- check 4: name collisions


def _squash(name: str) -> str:
    return name.lower().replace("_", "")


def check_name_collisions(idx: _Index) -> list[Finding]:
    out: list[Finding] = []
    by_schema: dict[str, list[str]] = defaultdict(list)
    for name in sorted(idx.all_objects):
        by_schema[split_qualified(name)[0].lower()].append(name)
    for schema, names in by_schema.items():
        lower: dict[str, list[str]] = defaultdict(list)
        squashed: dict[str, list[str]] = defaultdict(list)
        for n in names:
            lower[n.lower()].append(n)
            squashed[_squash(n)].append(n)
        for group in lower.values():
            if len(group) > 1:
                out.append(Finding("name_collisions", "case_collision", " | ".join(sorted(group)), f"schema {schema}",
                                   "names differ only by case: they collide in SQLite and confuse the model"))
        for group in squashed.values():
            if len({g.lower() for g in group}) > 1:
                out.append(Finding("name_collisions", "near_duplicate_name", " | ".join(sorted(group)), f"schema {schema}",
                                   "names differ only by case and underscores"))
    for e in idx.body.entities:
        lower_cols: dict[str, list[str]] = defaultdict(list)
        for a in e.attributes:
            lower_cols[a.column.lower()].append(a.column)
        for group in lower_cols.values():
            if len(set(group)) > 1:
                out.append(Finding("name_collisions", "case_collision", f"{e.name}: " + " | ".join(sorted(set(group))),
                                   f"entities.{e.name}", "column names differ only by case"))
    return out


# --------------------------------------------------------------------------- structure


def _split_type(t: str) -> tuple[str, str | None]:
    m = _TYPE.match(t)
    if not m:
        return t.strip().lower(), None
    return m[1].lower(), (m[2].replace(" ", "") if m[2] else None)


def _duplicates(values: Iterable[str]) -> list[str]:
    seen: set[str] = set()
    dupes: set[str] = set()
    for v in values:
        (dupes if v in seen else seen).add(v)
    return sorted(dupes)


def _join_pairs(idx: _Index) -> list[tuple[ColumnEq, str]]:
    pairs: list[tuple[ColumnEq, str]] = []
    for rel in idx.body.relationships:
        for i, text in enumerate(rel.conditions):
            try:
                parsed = parse_condition(text, idx.resolve)
            except ConditionParseError:
                continue  # reported by join_columns
            pairs += [(j, f"relationships.{rel.name}[{i}]") for j in parsed.joins]
    for path in idx.body.canonical_join_paths:
        for i, step in enumerate(path.path):
            try:
                parsed = parse_condition(step, idx.resolve)
            except ConditionParseError:
                continue
            pairs += [(j, f"canonical_join_paths.{path.name}.path[{i}]") for j in parsed.joins]
    return pairs


def check_structure(idx: _Index) -> list[Finding]:
    out: list[Finding] = []
    body = idx.body

    def dup(kind: str, values: Iterable[str], where: str) -> None:
        for d in _duplicates(values):
            out.append(Finding("structure", "duplicate_name", f"{kind}:{d}", where, f"{kind} {d!r} is defined more than once"))

    dup("entity", (e.name for e in body.entities), "entities")
    dup("table", (e.table_name for e in body.entities), "entities")
    dup("condition_type", (c.code for c in body.condition_types), "condition_types")
    dup("relationship", (r.name for r in body.relationships), "relationships")
    dup("canonical_join_path", (p.name for p in body.canonical_join_paths), "canonical_join_paths")
    dup("metric", (m.name for m in body.metrics), "metrics")
    dup("view", idx.views, "curated_views")
    dup("procedure", idx.procedures, "stored_procedures")
    dup("semantic_rule", (r.id for r in body.semantic_rules), "semantic_rules")
    for e in body.entities:
        dup(f"{e.name}.column", (a.column for a in e.attributes), f"entities.{e.name}")
        dup(f"{e.name}.attribute", (a.name for a in e.attributes), f"entities.{e.name}")

    for e in body.entities:
        for key in e.key_columns:
            if key not in e.columns:
                out.append(Finding("structure", "untyped_key_column", f"{e.name}.{key}", f"entities.{e.name}",
                                   "key column is named but not documented as an attribute (no datatype)"))
        if "IS_CURRENT" in e.columns and not e.default_filter:
            out.append(Finding("structure", "scd_without_default_filter", e.name, f"entities.{e.name}",
                               "has IS_CURRENT but no default_filter: joins can fan out across history rows"))

    for m in body.metrics:
        for i, text in enumerate([*m.row_filters, *([m.exclusion] if m.exclusion else [])]):
            if _AGGREGATE.search(_strip_literals(text)):
                out.append(Finding("structure", "aggregate_in_row_filter", m.name, f"metrics.{m.name}.filter[{i}]",
                                   "aggregate function inside a row filter cannot run in WHERE"))

    seen_pairs: set[str] = set()
    for j, where in _join_pairs(idx):
        if j.left.entity is None or j.right.entity is None:
            continue
        lt, rt = idx.column_type(j.left.entity, j.left.column), idx.column_type(j.right.entity, j.right.column)
        if lt is None or rt is None:
            continue
        subject = f"{j.left} = {j.right}"
        if subject in seen_pairs:
            continue
        seen_pairs.add(subject)
        (lb, ll), (rb, rl) = _split_type(lt), _split_type(rt)
        if lb != rb:
            out.append(Finding("structure", "key_type_mismatch", subject, where, f"{lt} vs {rt}"))
        elif ll != rl:
            out.append(Finding("structure", "key_length_mismatch", subject, where, f"{lt} vs {rt}"))

    types_by_column: dict[str, dict[str, list[str]]] = defaultdict(lambda: defaultdict(list))
    for e in body.entities:
        for a in e.attributes:
            types_by_column[a.column][_split_type(a.type)[0]].append(f"{e.name}:{a.type}")
    for col, by_base in sorted(types_by_column.items()):
        if len(by_base) > 1:
            detail = "; ".join(sorted(x for xs in by_base.values() for x in xs))
            out.append(Finding("structure", "column_type_conflict", col, "entities",
                               f"same column name with different base types: {detail}"))
    return out


# --------------------------------------------------------------------------- overlay coverage


def check_overlay_coverage(
    idx: _Index,
    view_columns: ViewColumnsOverlay,
    procedure_signatures: ProcedureSignaturesOverlay,
    local_mirror: LocalMirrorOverlay,
) -> list[Finding]:
    out: list[Finding] = []
    for v in idx.views:
        if v not in view_columns.views:
            out.append(Finding("overlay_coverage", "view_columns_missing", v, "overlays/view_columns.yml",
                               "no documented output columns: the view cannot be queried"))
    for p in idx.procedures:
        if p not in procedure_signatures.procedures:
            out.append(Finding("overlay_coverage", "procedure_signature_missing", p, "overlays/procedure_signatures.yml",
                               "no documented signature: the procedure cannot be executed"))
    for v in view_columns.views:
        if v not in idx.views:
            out.append(Finding("overlay_coverage", "overlay_unknown_object", v, "overlays/view_columns.yml",
                               "overlay describes a view the ontology does not document"))
    for p in procedure_signatures.procedures:
        if p not in idx.procedures:
            out.append(Finding("overlay_coverage", "overlay_unknown_object", p, "overlays/procedure_signatures.yml",
                               "overlay describes a procedure the ontology does not document"))
    for t in local_mirror.tables:
        if t not in idx.tables:
            out.append(Finding("overlay_coverage", "mirror_unknown_object", t, "overlays/local_mirror.yml", "not a documented entity table"))
        elif split_qualified(t)[0] != local_mirror.schema_name:
            out.append(Finding("overlay_coverage", "mirror_unknown_object", t, "overlays/local_mirror.yml",
                               f"mirror attaches only schema {local_mirror.schema_name!r}"))
    for t in idx.tables:
        if t not in local_mirror.tables:
            out.append(Finding("overlay_coverage", "mirror_missing_table", t, "overlays/local_mirror.yml",
                               "every documented entity table is mirrored locally (C1)"))
    for v in local_mirror.views:
        if v not in idx.views:
            out.append(Finding("overlay_coverage", "mirror_unknown_object", v, "overlays/local_mirror.yml", "not a documented view"))
        elif v not in view_columns.views:
            out.append(Finding("overlay_coverage", "mirror_view_without_columns", v, "overlays/local_mirror.yml",
                               "a mirrored view needs documented columns"))
    return out


# --------------------------------------------------------------------------- driver


def run_checks(
    body: OntologyBody,
    view_columns: ViewColumnsOverlay,
    procedure_signatures: ProcedureSignaturesOverlay,
    local_mirror: LocalMirrorOverlay,
) -> list[Finding]:
    idx = _Index(body)
    findings = [
        *check_join_columns(idx),
        *check_object_references(idx),
        *check_referenced_columns(idx, view_columns, procedure_signatures),
        *check_name_collisions(idx),
        *check_structure(idx),
        *check_overlay_coverage(idx, view_columns, procedure_signatures, local_mirror),
    ]
    # Same (check, code, subject) at several locations: keep each location, drop exact repeats.
    unique: dict[tuple[str, str, str, str], Finding] = {}
    for f in findings:
        unique.setdefault((f.check, f.code, f.subject, f.where), f)
    return sorted(unique.values(), key=lambda f: (f.check, f.code, f.subject, f.where))


def apply_waivers(findings: list[Finding], waivers: list[Waiver]) -> IntegrityReport:
    waived: list[tuple[Finding, str]] = []
    unwaived: list[Finding] = []
    used: set[tuple[str, int]] = set()
    for f in findings:
        hit: str | None = None
        for w in waivers:
            for i, m in enumerate(w.matches):
                if m.check == f.check and m.code == f.code and fnmatchcase(f.subject, m.subject):
                    used.add((w.id, i))
                    hit = hit or w.id
        if hit:
            waived.append((f, hit))
        else:
            unwaived.append(f)
    stale = [
        StaleWaiver(w.id, m.check, m.code, m.subject)
        for w in waivers
        for i, m in enumerate(w.matches)
        if (w.id, i) not in used
    ]
    return IntegrityReport(tuple(findings), tuple(waived), tuple(unwaived), tuple(stale))
