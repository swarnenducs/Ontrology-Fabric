"""``describe_object``: what the ontology documents about a name (plan.md §10, tool 2).

Answers "what does ZBGP mean?" / "what is fact_agreement_item?" from the ontology alone (no SQL). The lookup
is exact (case-insensitive) on: condition codes, entity names, table/view/procedure names (with or without
schema), metric names, column names and documented terms (synonyms). Nothing found -> NOT_DOCUMENTED.
"""
from __future__ import annotations

from fabric_mcp.ontology.loader import Ontology, normalize_term
from fabric_mcp.ontology.models import NOT_DOCUMENTED
from fabric_mcp.tools.models import DescribeObjectOutput, ObjectDescription


def _clean(d: dict) -> dict:
    return {k: v for k, v in d.items() if v not in (None, [], {}, "")}


def _entity(onto: Ontology, name: str) -> ObjectDescription:
    e = onto.entities[name]
    rels = [_clean({"name": r.name, "from": r.source_entity, "to": r.target_entity, "type": r.relationship_type,
                    "join": r.join_condition or r.join_conditions, "filter": r.filter})
            for r in onto.body.relationships if name in (r.source_entity, r.target_entity)]
    return ObjectDescription(kind="entity", name=e.name, object=e.table_name, definition=_clean({
        "description": e.description, "entity_type": e.entity_type, "grain": e.grain,
        "primary_key": e.primary_key, "business_key": e.business_key, "default_filter": e.default_filter,
        "synonyms": e.synonyms,
        "columns": [_clean({"column": a.column, "name": a.name, "type": a.type, "synonyms": a.synonyms})
                    for a in e.attributes],
        "relationships": rels,
        "available_locally": e.table_name in onto.mirror_objects,
    }))


def _view(onto: Ontology, view: str) -> ObjectDescription:
    v = next(x for _, x in onto.body.all_views if x.view == view)
    groups = [g for g, views in onto.body.curated_views.items() if any(x.view == view for x in views)]
    cols = onto.view_columns.views.get(view)
    return ObjectDescription(kind="view", name=view, object=view, definition=_clean({
        "purpose": v.purpose, "group": groups[0] if groups else None,
        "columns": [_clean({"column": c.name, "type": c.type}) for c in cols.columns] if cols else [],
        "queryable": view in onto.queryable_views, "available_locally": view in onto.mirror_objects,
        "note": None if cols else "columns not documented yet (workbook missing): the view cannot be queried",
    }))


def _procedure(onto: Ontology, proc: str) -> ObjectDescription:
    p = next(x for x in onto.body.stored_procedures if x.procedure == proc)
    sig = onto.procedure_signatures.procedures.get(proc)
    return ObjectDescription(kind="procedure", name=proc, object=proc, definition=_clean({
        "purpose": p.purpose,
        "parameters": [_clean({"name": x.name, "type": x.type, "direction": x.direction}) for x in sig.parameters] if sig else [],
        "executable": proc in onto.executable_procedures,
        "note": None if sig else "signature not documented yet (workbook missing): the procedure cannot be run",
    }))


def _metric(onto: Ontology, name: str) -> ObjectDescription:
    m = next(x for x in onto.body.metrics if x.name == name)
    return ObjectDescription(kind="metric", name=m.name, definition=m.model_dump(mode="json", exclude_none=True,
                                                                                   exclude_defaults=True))


def _code(onto: Ontology, code: str) -> ObjectDescription:
    c = onto.condition_code_index[code]
    return ObjectDescription(kind="condition_code", name=c.code, object=c.object, definition=_clean({
        "meaning": c.meaning, "entity": c.entity, "columns": dict(c.columns),
        "join_target": str(c.join_target) if c.join_target else None, "documented_formula": c.documented_formula,
    }))


def _column(onto: Ontology, column: str) -> list[ObjectDescription]:
    out = []
    for e in onto.body.entities:
        for a in e.attributes:
            if a.column.lower() == column.lower():
                out.append(ObjectDescription(kind="column", name=a.column, object=e.table_name, definition=_clean(
                    {"entity": e.name, "name": a.name, "type": a.type, "synonyms": a.synonyms})))
    return out


def describe_object(onto: Ontology, name: str) -> DescribeObjectOutput:
    query = name.strip()
    key = query.lower()
    matches: list[ObjectDescription] = []

    code = query.upper()
    if code in onto.condition_code_index:
        matches.append(_code(onto, code))
    for e in onto.body.entities:
        if key in (e.name.lower(), e.table_name.lower(), e.table_name.split(".")[-1].lower()):
            matches.append(_entity(onto, e.name))
    candidates = [query] if "." in query else [query, f"dbo.{query}"]
    for cand in candidates:
        obj = onto.canonical_object(cand)
        if obj is None:
            continue
        if obj in onto.view_objects:
            matches.append(_view(onto, obj))
        elif obj in onto.procedure_objects:
            matches.append(_procedure(onto, obj))
        break
    for m in onto.body.metrics:
        if m.name.lower() == key:
            matches.append(_metric(onto, m.name))
    matches += _column(onto, query)
    if not matches:
        targets = onto.lookup_term(normalize_term(query))
        for t in dict.fromkeys(targets):
            matches.append(ObjectDescription(kind="term", name=query, object=t.object, definition=_clean(
                {"entity": t.entity, "column": t.column, "source": t.source})))

    unique = list({(m.kind, m.name, m.object): m for m in matches}.values())
    if not unique:
        return DescribeObjectOutput(status="not_documented", query=query,
                                    message=f"{NOT_DOCUMENTED}: '{query}' is not described in the ontology")
    return DescribeObjectOutput(status="ok", query=query, matches=unique)
