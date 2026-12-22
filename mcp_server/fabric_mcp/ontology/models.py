"""Pydantic models for every section of the ontology YAML and for the overlays.

The models mirror the supplied YAML exactly, including its known irregularities (OI-09..OI-13 in
docs/IMPLEMENTATION_NOTES.md): ``join_condition`` vs ``join_conditions``, ``preferred_view`` vs
``curated_views`` vs ``source_procedure``, ``primary_key: NOT_DOCUMENTED`` and list-valued business keys.

Every model forbids unknown keys, so a new or misspelled key in the ontology fails loudly instead of
being silently ignored.
"""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

NOT_DOCUMENTED = "NOT_DOCUMENTED"


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


def split_qualified(name: str) -> tuple[str, str]:
    """``'dbo.vw_x'`` -> ``('dbo', 'vw_x')``. Raises ValueError for an unqualified name."""
    schema, sep, obj = name.partition(".")
    if not sep or not schema or not obj or "." in obj:
        raise ValueError(f"expected a schema-qualified name like 'dbo.object', got {name!r}")
    return schema, obj


# --------------------------------------------------------------------------- ontology sections


class EvidencePolicy(_Strict):
    rule: str
    requirements: list[str]


class Attribute(_Strict):
    name: str
    column: str
    type: str
    synonyms: list[str] = Field(default_factory=list)


class Entity(_Strict):
    name: str
    table_name: str
    entity_type: str
    description: str
    primary_key: str | None = None
    business_key: str | list[str] | None = None
    default_filter: str | None = None
    grain: str | None = None
    synonyms: list[str] = Field(default_factory=list)
    attributes: list[Attribute]

    @field_validator("table_name")
    @classmethod
    def _qualified(cls, v: str) -> str:
        split_qualified(v)
        return v

    @property
    def schema_name(self) -> str:
        return split_qualified(self.table_name)[0]

    @property
    def object_name(self) -> str:
        return split_qualified(self.table_name)[1]

    @property
    def columns(self) -> dict[str, Attribute]:
        return {a.column: a for a in self.attributes}

    @property
    def key_columns(self) -> list[str]:
        """Primary and business key column names as documented (``NOT_DOCUMENTED`` excluded)."""
        keys: list[str] = []
        for k in (self.primary_key, self.business_key):
            if k is None:
                continue
            for name in [k] if isinstance(k, str) else k:
                if name != NOT_DOCUMENTED and name not in keys:
                    keys.append(name)
        return keys


class ConditionType(_Strict):
    code: str
    meaning: str
    entity: str
    price_column: str | None = None
    customer_column: str | None = None
    distributor_column: str | None = None
    cot_column: str | None = None
    join_target: str | None = None
    documented_formula: str | None = None

    @property
    def columns(self) -> dict[str, str]:
        """Role -> column for every column this code documents on its entity."""
        roles = {
            "price": self.price_column,
            "customer": self.customer_column,
            "distributor": self.distributor_column,
            "class_of_trade": self.cot_column,
        }
        return {role: col for role, col in roles.items() if col}


class Relationship(_Strict):
    name: str
    source_entity: str
    target_entity: str
    relationship_type: str
    join_condition: str | None = None
    join_conditions: list[str] | None = None
    filter: str | None = None
    optional_sales_org_condition: str | None = None
    evidence_scope: str | None = None

    @model_validator(mode="after")
    def _one_join_form(self) -> Relationship:
        if (self.join_condition is None) == (self.join_conditions is None):
            raise ValueError(f"relationship {self.name!r}: give exactly one of join_condition / join_conditions")
        if self.join_conditions is not None and not self.join_conditions:
            raise ValueError(f"relationship {self.name!r}: join_conditions is empty")
        return self

    @property
    def conditions(self) -> list[str]:
        """Join alternatives in document order. The first one is the default edge."""
        return [self.join_condition] if self.join_condition is not None else list(self.join_conditions or [])


class CanonicalJoinPath(_Strict):
    name: str
    path: list[str]
    filters: list[str] = Field(default_factory=list)
    agreement_item_filter: str | None = None


class Metric(_Strict):
    name: str
    formula: str
    filter: str | None = None
    filters: list[str] = Field(default_factory=list)
    exclusion: str | None = None
    grain: str | None = None
    description: str | None = None
    semantic_note: str | None = None
    documented_implementation: str | None = None
    line_value_formula: str | None = None
    safeguard: str | None = None
    preferred_view: str | None = None
    curated_views: list[str] = Field(default_factory=list)
    source_procedure: str | None = None
    status_logic: list[str] = Field(default_factory=list)
    tiers: list[str] = Field(default_factory=list)

    @property
    def views(self) -> list[str]:
        return ([self.preferred_view] if self.preferred_view else []) + list(self.curated_views)

    @property
    def row_filters(self) -> list[str]:
        return ([self.filter] if self.filter else []) + list(self.filters)


class CuratedView(_Strict):
    view: str
    purpose: str

    @field_validator("view")
    @classmethod
    def _qualified(cls, v: str) -> str:
        split_qualified(v)
        return v


class StoredProcedure(_Strict):
    procedure: str
    purpose: str

    @field_validator("procedure")
    @classmethod
    def _qualified(cls, v: str) -> str:
        split_qualified(v)
        return v


class SemanticRule(_Strict):
    id: str
    rule: str


class TermMapping(_Strict):
    term: str
    mapping: str


class AmbiguityRule(_Strict):
    default: str | None = None
    ask_or_disambiguate_when: list[str] = Field(default_factory=list)
    possible_meanings: list[TermMapping] = Field(default_factory=list)
    possible_roles: list[TermMapping] = Field(default_factory=list)


class ExampleMapping(_Strict):
    entity: str | None = None
    preferred_view: str | None = None
    preferred_procedure: str | None = None
    fields: list[str] = Field(default_factory=list)
    group_by: list[str] = Field(default_factory=list)
    metric: str | None = None
    filter: str | None = None
    filters: list[str] = Field(default_factory=list)
    account_field: str | None = None
    family_field: str | None = None
    inputs: list[str] = Field(default_factory=list)
    outputs: list[str] = Field(default_factory=list)

    @property
    def output_columns(self) -> list[str]:
        """Every column name the mapping lists as a field/output (not procedure inputs)."""
        cols = [*self.fields, *self.group_by, *self.outputs]
        cols += [c for c in (self.account_field, self.family_field) if c]
        return cols


class NLExample(_Strict):
    synonyms: list[str] = Field(default_factory=list)
    question: str
    mapping: ExampleMapping


class BusinessIntent(_Strict):
    id: str = Field(min_length=1, max_length=200)
    question: str = Field(min_length=1, max_length=4096)
    synonyms: list[str] = Field(default_factory=list, max_length=64)
    source_objects: list[str] = Field(default_factory=list)
    preferred_view: str | None = None
    evidence: dict = Field(default_factory=dict)


class OntologyBody(_Strict):
    business_intents: list[BusinessIntent] = Field(default_factory=list, max_length=100)
    intent_version: str | None = None
    name: str
    version: str
    domain: str
    purpose: str
    evidence_policy: EvidencePolicy
    entities: list[Entity]
    condition_types: list[ConditionType]
    relationships: list[Relationship]
    canonical_join_paths: list[CanonicalJoinPath]
    metrics: list[Metric]
    curated_views: dict[str, list[CuratedView]]
    stored_procedures: list[StoredProcedure]
    semantic_rules: list[SemanticRule]
    ambiguity_resolution: dict[str, AmbiguityRule]
    natural_language_examples: list[NLExample]
    documented_gaps_and_cautions: list[str]

    @property
    def all_views(self) -> list[tuple[str, CuratedView]]:
        """(group, view) pairs in document order."""
        return [(group, v) for group, views in self.curated_views.items() for v in views]


class OntologyDocument(_Strict):
    full_source: str | None = None
    ontology: OntologyBody


# --------------------------------------------------------------------------- overlays


class OverlayColumn(_Strict):
    name: str
    type: str


class ViewColumnsEntry(_Strict):
    evidence: str = Field(min_length=1, description="Workbook location the columns were read from")
    columns: list[OverlayColumn] = Field(min_length=1)


class ViewColumnsOverlay(_Strict):
    source: str | None = None
    views: dict[str, ViewColumnsEntry] = Field(default_factory=dict)


class ProcedureParameter(_Strict):
    name: str
    type: str
    direction: Literal["in", "out", "inout"] = "in"


class ProcedureSignature(_Strict):
    evidence: str = Field(min_length=1)
    parameters: list[ProcedureParameter] = Field(default_factory=list)
    result_sets: list[list[OverlayColumn]] = Field(default_factory=list)


class ProcedureSignaturesOverlay(_Strict):
    source: str | None = None
    procedures: dict[str, ProcedureSignature] = Field(default_factory=dict)


class LocalMirrorOverlay(_Strict):
    schema_name: str = Field(alias="schema")
    tables: list[str]
    views: list[str] = Field(default_factory=list)

    model_config = ConfigDict(extra="forbid", frozen=True, populate_by_name=True)


# --------------------------------------------------------------------------- waivers


IntegrityCheck = Literal[
    "join_columns",
    "object_references",
    "referenced_columns",
    "name_collisions",
    "structure",
    "overlay_coverage",
]


class WaiverMatch(_Strict):
    check: IntegrityCheck
    code: str
    subject: str = Field(description="fnmatch pattern over the finding subject")


class Waiver(_Strict):
    id: str
    title: str
    description: str
    impact: str
    handling: str
    matches: list[WaiverMatch] = Field(min_length=1)


class WaiverFile(_Strict):
    waivers: list[Waiver] = Field(default_factory=list)

    @model_validator(mode="after")
    def _unique_ids(self) -> WaiverFile:
        ids = [w.id for w in self.waivers]
        dupes = sorted({i for i in ids if ids.count(i) > 1})
        if dupes:
            raise ValueError(f"duplicate waiver ids: {dupes}")
        return self
