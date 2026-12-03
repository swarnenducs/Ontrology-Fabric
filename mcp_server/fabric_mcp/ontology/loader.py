"""Load the ontology YAML, merge the overlays, run the integrity checks and build the lookups.

Lookups (plan.md §4.1):
  object_allowlist     documented entity tables + curated views (schema-qualified, case preserved)
  column_allowlist     object -> columns: typed entity attributes; view columns only from the overlay
  synonym_index        normalized term -> documented targets (entities and attributes)
  condition_code_index ZBPR/ZBGP/... -> meaning, entity, documented columns

Key columns that the ontology names but does not type are deliberately absent (C2): adding them would
invent a datatype. Procedures are executable only when their signature is in the overlay.

``load_ontology`` raises ``OntologyIntegrityError`` when a finding is not waived or a waiver is stale,
so the app fails loudly at startup (plan.md §4.2).
"""
from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Mapping
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from types import MappingProxyType
from typing import Any, Literal

import yaml
from pydantic import ValidationError

from fabric_mcp.ontology.conditions import ColumnRef, ConditionParseError, ParsedCondition, parse_column_ref, parse_condition
from fabric_mcp.ontology.integrity import Finding, IntegrityReport, apply_waivers, run_checks
from fabric_mcp.ontology.models import (
    Entity,
    LocalMirrorOverlay,
    NLExample,
    OntologyBody,
    OntologyDocument,
    ProcedureSignaturesOverlay,
    ViewColumnsOverlay,
    WaiverFile,
)

VIEW_COLUMNS_FILE = "view_columns.yml"
PROCEDURE_SIGNATURES_FILE = "procedure_signatures.yml"
LOCAL_MIRROR_FILE = "local_mirror.yml"


class OntologyLoadError(RuntimeError):
    """A file is missing or does not match the expected schema."""


class OntologyIntegrityError(RuntimeError):
    """Integrity checks found unwaived issues or stale waivers."""

    def __init__(self, report: IntegrityReport) -> None:
        super().__init__("ontology integrity check failed:\n" + report.summary())
        self.report = report


# --------------------------------------------------------------------------- lookup value types

SynonymSource = Literal["synonym", "entity_name", "attribute_name"]
_SOURCE_RANK: dict[str, int] = {"synonym": 0, "entity_name": 1, "attribute_name": 2}


@dataclass(frozen=True, slots=True)
class SynonymTarget:
    entity: str
    object: str  # schema-qualified table name
    column: str | None  # None when the term names the entity itself
    source: SynonymSource


@dataclass(frozen=True, slots=True)
class ConditionCodeInfo:
    code: str
    meaning: str
    entity: str
    object: str
    columns: Mapping[str, str]  # role -> column, e.g. {"price": "AGREEMENT_DERIVED_EA_AMOUNT"}
    join_target: ColumnRef | None
    documented_formula: str | None


@dataclass(frozen=True, slots=True)
class JoinEdge:
    relationship: str
    source_entity: str
    target_entity: str
    relationship_type: str
    condition: ParsedCondition
    filters: tuple[ParsedCondition, ...]
    optional_conditions: tuple[ParsedCondition, ...]
    is_default: bool  # False for the alternative join_conditions entries (OI-09)


@dataclass(frozen=True, slots=True)
class CanonicalPath:
    name: str
    steps: tuple[ParsedCondition, ...]
    filters: tuple[ParsedCondition, ...]

    @property
    def entities(self) -> frozenset[str]:
        return frozenset(r.entity for c in (*self.steps, *self.filters) for r in c.refs if r.entity)


# --------------------------------------------------------------------------- the loaded ontology


@dataclass(frozen=True)
class Ontology:
    body: OntologyBody
    view_columns: ViewColumnsOverlay
    procedure_signatures: ProcedureSignaturesOverlay
    local_mirror: LocalMirrorOverlay
    integrity: IntegrityReport
    entities: Mapping[str, Entity]
    entity_by_object: Mapping[str, Entity]
    table_objects: frozenset[str]
    view_objects: frozenset[str]
    procedure_objects: frozenset[str]
    object_allowlist: frozenset[str]
    column_allowlist: Mapping[str, frozenset[str]]
    column_types: Mapping[str, Mapping[str, str]]
    queryable_views: frozenset[str]
    executable_procedures: frozenset[str]
    mirror_objects: frozenset[str]
    synonym_index: Mapping[str, tuple[SynonymTarget, ...]]
    condition_code_index: Mapping[str, ConditionCodeInfo]
    join_edges: tuple[JoinEdge, ...]
    canonical_paths: tuple[CanonicalPath, ...]
    usable_examples: tuple[NLExample, ...]

    def canonical_object(self, name: str) -> str | None:
        """Case-insensitive lookup that returns the documented spelling, or None (also when ambiguous)."""
        if name in self.object_allowlist or name in self.procedure_objects:
            return name
        hits = [o for o in (*self.object_allowlist, *self.procedure_objects) if o.lower() == name.lower()]
        return hits[0] if len(hits) == 1 else None

    def lookup_term(self, term: str) -> tuple[SynonymTarget, ...]:
        return self.synonym_index.get(normalize_term(term), ())

    @property
    def ambiguous_terms(self) -> frozenset[str]:
        return frozenset(t for t, targets in self.synonym_index.items() if len({(x.entity, x.column) for x in targets}) > 1)


# --------------------------------------------------------------------------- helpers


def normalize_term(term: str) -> str:
    return re.sub(r"\s+", " ", term.strip().lower())


def _split_camel(name: str) -> str:
    return re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", name).lower()


def _read_yaml(path: Path, what: str) -> Any:
    if not path.is_file():
        hint = " (run scripts/extract_ontology_yaml.py)" if what == "ontology" else " (run scripts/extract_workbook_overlays.py)"
        raise OntologyLoadError(f"{what} file not found: {path}{hint}")
    try:
        return yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise OntologyLoadError(f"{what} file is not valid YAML: {path}: {exc}") from exc


_SPLIT_TAIL = re.compile(r"^\d+\s*\)$")


def repair_split_types(raw: Any) -> list[Finding]:
    """Rejoin attribute types that YAML flow syntax split at the comma (OI-18).

    ``{name: x, column: X, type: decimal(18,6)}`` is a flow mapping, so YAML reads it as
    ``type: 'decimal(18'`` plus a stray key ``'6)'`` with a null value. The documented text is recovered
    exactly by rejoining the two parts; nothing else is changed. Each repair is returned as a finding so
    it stays visible (and waivable) until the ontology quotes its types.
    """
    findings: list[Finding] = []
    try:
        entities = raw["ontology"]["entities"]
    except (TypeError, KeyError):
        return findings
    for entity in entities or []:
        if not isinstance(entity, dict):
            continue
        for attr in entity.get("attributes") or []:
            if not isinstance(attr, dict):
                continue
            stray = [k for k, v in attr.items() if v is None and isinstance(k, (str, int)) and _SPLIT_TAIL.match(str(k))]
            typ = attr.get("type")
            if len(stray) != 1 or not isinstance(typ, str) or typ.count("(") != typ.count(")") + 1:
                continue
            attr["type"] = f"{typ},{stray[0]}"
            del attr[stray[0]]
            findings.append(Finding("structure", "yaml_split_type", f"{entity.get('name')}.{attr.get('column')}",
                                    f"entities.{entity.get('name')}.attributes",
                                    f"unquoted type in a YAML flow mapping was split at the comma; rejoined as {attr['type']!r}"))
    return findings


def _validate(model: type, data: Any, path: Path) -> Any:
    try:
        return model.model_validate(data if data is not None else {})
    except ValidationError as exc:
        raise OntologyLoadError(f"{path} does not match the expected schema:\n{exc}") from exc


def _build_synonyms(body: OntologyBody) -> dict[str, tuple[SynonymTarget, ...]]:
    acc: dict[str, set[SynonymTarget]] = defaultdict(set)
    for e in body.entities:
        acc[_split_camel(e.name)].add(SynonymTarget(e.name, e.table_name, None, "entity_name"))
        for s in e.synonyms:
            acc[normalize_term(s)].add(SynonymTarget(e.name, e.table_name, None, "synonym"))
        for a in e.attributes:
            acc[normalize_term(a.name.replace("_", " "))].add(SynonymTarget(e.name, e.table_name, a.column, "attribute_name"))
            for s in a.synonyms:
                acc[normalize_term(s)].add(SynonymTarget(e.name, e.table_name, a.column, "synonym"))
    return {
        term: tuple(sorted(targets, key=lambda t: (_SOURCE_RANK[t.source], t.entity, t.column or "")))
        for term, targets in sorted(acc.items())
    }


def _resolver(body: OntologyBody):
    names = {e.name: e.name for e in body.entities}
    names |= {e.table_name: e.name for e in body.entities}
    names |= {e.object_name: e.name for e in body.entities}
    return names.get


# The builders below skip anything that does not parse or resolve: those items are integrity findings,
# so with enforce=True they never get here, and with enforce=False the caller still gets a report.


def _parse_or_none(text: str, resolve, default_entity: str | None = None) -> ParsedCondition | None:
    try:
        parsed = parse_condition(text, resolve, default_entity)
    except ConditionParseError:
        return None
    return parsed if all(r.entity for r in parsed.refs) else None


def _build_edges(body: OntologyBody) -> tuple[JoinEdge, ...]:
    resolve = _resolver(body)
    edges: list[JoinEdge] = []
    for rel in body.relationships:
        filters = tuple(c for c in [_parse_or_none(rel.filter, resolve)] if c) if rel.filter else ()
        optional = (tuple(c for c in [_parse_or_none(rel.optional_sales_org_condition, resolve)] if c)
                    if rel.optional_sales_org_condition else ())
        for i, text in enumerate(rel.conditions):
            if (cond := _parse_or_none(text, resolve)) is not None and cond.joins:
                edges.append(JoinEdge(rel.name, rel.source_entity, rel.target_entity, rel.relationship_type,
                                      cond, filters, optional, is_default=(i == 0)))
    return tuple(edges)


def _build_paths(body: OntologyBody) -> tuple[CanonicalPath, ...]:
    resolve = _resolver(body)
    out: list[CanonicalPath] = []
    for p in body.canonical_join_paths:
        parsed = [_parse_or_none(s, resolve) for s in p.path]
        extra = [_parse_or_none(f, resolve) for f in p.filters]
        if p.agreement_item_filter:
            extra.append(_parse_or_none(p.agreement_item_filter, resolve, default_entity="AgreementItem"))
        if None in parsed or None in extra:
            continue  # a broken path is never offered as canonical
        steps = tuple(c for c in parsed if c.joins)
        filters = [c for c in parsed if not c.joins]  # e.g. the path step AgreementItem.CONDITION_TYPE = 'ZBGP'
        out.append(CanonicalPath(p.name, steps, tuple([*filters, *extra])))
    return tuple(out)


def _build_condition_codes(body: OntologyBody, entities: Mapping[str, Entity]) -> dict[str, ConditionCodeInfo]:
    resolve = _resolver(body)
    out: dict[str, ConditionCodeInfo] = {}
    for ct in body.condition_types:
        if ct.entity not in entities:
            continue
        target = None
        if ct.join_target:
            try:
                target = parse_column_ref(ct.join_target, resolve)
            except ConditionParseError:
                continue
        out[ct.code] = ConditionCodeInfo(ct.code, ct.meaning, ct.entity, entities[ct.entity].table_name,
                                         MappingProxyType(dict(ct.columns)), target, ct.documented_formula)
    return out


# --------------------------------------------------------------------------- public API


def load_ontology(ontology_path: Path, overlays_dir: Path, waivers_path: Path, *, enforce: bool = True) -> Ontology:
    """Load and check the ontology. With ``enforce`` (the default) an unclean integrity report raises."""
    raw = _read_yaml(ontology_path, "ontology")
    repairs = repair_split_types(raw)
    doc: OntologyDocument = _validate(OntologyDocument, raw, ontology_path)
    body = doc.ontology
    view_columns: ViewColumnsOverlay = _validate(
        ViewColumnsOverlay, _read_yaml(overlays_dir / VIEW_COLUMNS_FILE, "overlay"), overlays_dir / VIEW_COLUMNS_FILE)
    proc_sigs: ProcedureSignaturesOverlay = _validate(
        ProcedureSignaturesOverlay, _read_yaml(overlays_dir / PROCEDURE_SIGNATURES_FILE, "overlay"), overlays_dir / PROCEDURE_SIGNATURES_FILE)
    mirror: LocalMirrorOverlay = _validate(
        LocalMirrorOverlay, _read_yaml(overlays_dir / LOCAL_MIRROR_FILE, "overlay"), overlays_dir / LOCAL_MIRROR_FILE)
    waivers: WaiverFile = _validate(WaiverFile, _read_yaml(waivers_path, "waivers"), waivers_path)

    findings = sorted([*repairs, *run_checks(body, view_columns, proc_sigs, mirror)],
                      key=lambda f: (f.check, f.code, f.subject, f.where))
    report = apply_waivers(findings, waivers.waivers)
    if enforce and not report.ok:
        raise OntologyIntegrityError(report)
    return build_ontology(body, view_columns, proc_sigs, mirror, report)


def build_ontology(
    body: OntologyBody,
    view_columns: ViewColumnsOverlay,
    proc_sigs: ProcedureSignaturesOverlay,
    mirror: LocalMirrorOverlay,
    report: IntegrityReport,
) -> Ontology:
    entities = {e.name: e for e in body.entities}
    tables = frozenset(e.table_name for e in body.entities)
    views = frozenset(v.view for _, v in body.all_views)
    procedures = frozenset(p.procedure for p in body.stored_procedures)

    column_types: dict[str, Mapping[str, str]] = {}
    for e in body.entities:
        column_types[e.table_name] = MappingProxyType({a.column: a.type for a in e.attributes})
    for name, entry in view_columns.views.items():
        if name in views:  # overlay entries for undocumented objects are findings, never allowlisted
            column_types[name] = MappingProxyType({c.name: c.type for c in entry.columns})

    queryable_views = frozenset(n for n in view_columns.views if n in views)
    executable = frozenset(n for n in proc_sigs.procedures if n in procedures)

    undocumented = {f.subject for f in report.findings if f.check == "object_references"}
    usable_examples = tuple(
        ex for ex in body.natural_language_examples
        if not ({ex.mapping.preferred_view, ex.mapping.preferred_procedure} & undocumented)
    )

    edges = _build_edges(body)
    paths = _build_paths(body)
    codes = _build_condition_codes(body, entities)

    return Ontology(
        body=body,
        view_columns=view_columns,
        procedure_signatures=proc_sigs,
        local_mirror=mirror,
        integrity=report,
        entities=MappingProxyType(entities),
        entity_by_object=MappingProxyType({e.table_name: e for e in body.entities}),
        table_objects=tables,
        view_objects=views,
        procedure_objects=procedures,
        object_allowlist=tables | views,
        column_allowlist=MappingProxyType({o: frozenset(c) for o, c in column_types.items()}),
        column_types=MappingProxyType(column_types),
        queryable_views=queryable_views,
        executable_procedures=executable,
        mirror_objects=frozenset(t for t in mirror.tables if t in tables) | frozenset(v for v in mirror.views if v in queryable_views),
        synonym_index=MappingProxyType(_build_synonyms(body)),
        condition_code_index=MappingProxyType(codes),
        join_edges=edges,
        canonical_paths=paths,
        usable_examples=usable_examples,
    )


@lru_cache(maxsize=4)
def _cached(ontology_path: Path, overlays_dir: Path, waivers_path: Path) -> Ontology:
    return load_ontology(ontology_path, overlays_dir, waivers_path)


def get_ontology(settings=None) -> Ontology:
    """The process-wide ontology for ``settings`` (default: ``get_settings()``), checked and cached."""
    if settings is None:
        from fabric_mcp.config import get_settings

        settings = get_settings()
    return _cached(
        settings.resolve(settings.ONTOLOGY_PATH),
        settings.resolve(settings.OVERLAYS_DIR),
        settings.resolve(settings.ONTOLOGY_WAIVERS_PATH),
    )
