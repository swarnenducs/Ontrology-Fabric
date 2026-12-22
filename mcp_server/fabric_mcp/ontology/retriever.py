"""Question -> ``GroundingContext`` (plan.md §6.2; MCP ``resolve_ontology`` in Phase 8).

1. **Exact/synonym pass** (lexical, deterministic). Pins:
   * ontology synonyms, entity names and attribute names (longest match first, light plural stemming);
     single-word attribute-name matches (``quarter``, ``year``) are *weak*: kept in the trace but they
     add no entity, because they are too generic to decide a join;
   * condition codes (``ZBPR``…), schema objects (``dim_product``, ``vw_…``, ``usp_…``) and column names
     written literally; an object, code or column that is not documented is reported as NOT_DOCUMENTED;
   * metrics, views and procedures whose significant name words all appear in the question.
2. **Vector pass** (optional): per-type top-k from the Chroma index with a distance ceiling.
3. **Expansion**: the core entities (strong pins + entities of pinned metrics; vector hits are only
   candidates) go to ``find_join_path``; documented edges among all context entities are listed.
4. **Always injected**: every semantic rule, every condition type, the documented gaps and the ambiguity
   blocks relevant to the question.

Nothing here invents an object: every item in the context comes from the loaded ontology.
"""
from __future__ import annotations

import math
import re
from collections import Counter
from collections.abc import Iterable
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field

from fabric_mcp.ontology.graph import JoinPlan, JoinStep, get_graph, render_condition
from fabric_mcp.ontology.loader import Ontology, SynonymTarget
from fabric_mcp.ontology.models import NOT_DOCUMENTED
from fabric_mcp.ontology.vector_index import (
    DocType,
    OntologyIndex,
    VectorHit,
    entities_in_text,
    humanize,
    metric_entities,
)

TOP_K: dict[DocType, int] = {"entity": 4, "metric": 3, "view": 3, "procedure": 2, "example": 2}

_STOP = {"a", "an", "and", "by", "ea", "for", "in", "of", "on", "per", "the", "to", "vs", "with", "vw", "usp",
         "agent", "agentview", "view", "is", "are", "what", "which", "how", "this", "our", "percent"}
_CODE = re.compile(r"\b(ZB[A-Z0-9]{2})\b", re.I)
_OBJECT = re.compile(r"\b(?:([A-Za-z_][A-Za-z0-9_]*)\.)?((?:dim|fact|gld|vw|usp|xref|ml)_[A-Za-z0-9_]+)\b", re.I)
_COLUMN = re.compile(r"\b[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+\b")
_CLASSIFICATION = re.compile(
    rf"(?i:\bclassified\s+as)\s+{_COLUMN.pattern}"
    rf"(?:(?:\s*,\s*(?:(?i:or|and)\s+)?|\s+(?i:or|and)\s+){_COLUMN.pattern})*"
)
_SOURCE_STRONG = {"synonym", "entity_name"}


# --------------------------------------------------------------------------- text normalisation


def _stem(token: str) -> str:
    """Very light stemming, applied to the question and to ontology terms alike
    (customers -> customer, expiring / expire / expires -> expir)."""
    if len(token) > 4 and token.endswith("ies"):
        return token[:-3] + "y"
    if len(token) > 3 and token.endswith("s") and not token.endswith("ss"):
        token = token[:-1]
    if len(token) > 5 and token.endswith("ing"):
        return token[:-3]
    if len(token) > 4 and token.endswith("ed"):
        return token[:-2]
    if len(token) > 4 and token.endswith("e"):
        return token[:-1]
    return token


def _words(text: str) -> list[str]:
    text = text.replace("%", " percent ").replace("'s", " ")
    return re.findall(r"[a-z0-9]+", text.lower())


def tokens(text: str) -> list[str]:
    return [_stem(t) for t in _words(text)]


def _name_words(name: str) -> set[str]:
    return {t for t in tokens(humanize(name)) if t not in _STOP}


def _terms(text: str) -> set[str]:
    words = _words(text)
    # Business questions often collapse a compound used in a schema name.
    return {("penetrat" if part == "penetration" else _stem(part)) for word in words if word not in _STOP
            for part in (("under", word[5:]) if word.startswith("underpenetr") else (word,))}


class HybridRanker:
    """Combine cosine similarity with rare-word overlap across short catalog descriptions."""

    def __init__(self, descriptions: dict[str, list[str]]):
        self.docs = {key: [_terms(t) for t in texts] for key, texts in descriptions.items()}
        counts = Counter(word for variants in self.docs.values() for word in set().union(*variants))
        self.weights = {w: 1 + math.log((1 + len(self.docs)) / (1 + n)) for w, n in counts.items()}

    def rank(self, question: str, distances: dict[str, float], limit: int) -> list[str]:
        query = _terms(question)

        def weight(words):
            return sum(self.weights.get(w, 1) for w in sorted(words))

        scores = {}
        for key, variants in self.docs.items():
            overlap = 0.0
            for terms in variants:
                shared = query & terms
                if len(shared) >= 2:
                    overlap = max(overlap, weight(shared) / math.sqrt(weight(query) * weight(terms)))
            if key in distances or overlap >= 0.42:
                scores[key] = overlap + max(0, 1 - distances.get(key, 1))
        return sorted(scores, key=lambda k: (-scores[k], k))[:limit]


# --------------------------------------------------------------------------- output models


class PinnedTerm(BaseModel):
    model_config = ConfigDict(frozen=True)

    term: str  # as found in the question
    kind: Literal["synonym", "condition_code", "object", "column", "metric", "view", "procedure", "clarification"]
    entity: str | None = None
    object: str | None = None
    column: str | None = None
    strong: bool = True
    candidates: list[str] = Field(default_factory=list)  # "Entity.COLUMN" when the term is ambiguous


class ColumnContext(BaseModel):
    column: str
    type: str
    name: str
    synonyms: list[str] = Field(default_factory=list)


class EntityContext(BaseModel):
    name: str
    object: str
    role: Literal["core", "join", "candidate"]
    description: str
    default_filter: str | None = None
    keys: list[str] = Field(default_factory=list)
    columns: list[ColumnContext]
    reasons: list[str] = Field(default_factory=list)


class MetricContext(BaseModel):
    name: str
    definition: dict[str, Any]
    entities: list[str]
    pinned: bool
    reasons: list[str] = Field(default_factory=list)


class ViewContext(BaseModel):
    view: str
    purpose: str
    queryable: bool  # columns documented (workbook overlay) - otherwise fall back to base tables
    available_locally: bool
    columns: list[str] = Field(default_factory=list)
    reasons: list[str] = Field(default_factory=list)


class ProcedureContext(BaseModel):
    procedure: str
    purpose: str
    executable: bool  # documented signature (workbook overlay)
    parameters: list[str] = Field(default_factory=list)
    reasons: list[str] = Field(default_factory=list)


class ExampleContext(BaseModel):
    question: str
    mapping: dict[str, Any]


class ConditionTypeContext(BaseModel):
    code: str
    meaning: str
    object: str
    columns: dict[str, str]
    join_target: str | None = None
    documented_formula: str | None = None


class AmbiguityContext(BaseModel):
    topic: str
    default: str | None = None
    ask_or_disambiguate_when: list[str] = Field(default_factory=list)
    options: dict[str, str] = Field(default_factory=dict)  # term -> documented mapping
    matched: list[str] = Field(default_factory=list)  # option terms the question already uses
    clarified: str | None = None  # the option an earlier clarification chose


class ClarificationContext(BaseModel):
    """An earlier answer to a clarifying question, resolved against the documented ambiguity options."""
    term: str
    meaning: str
    topic: str | None = None
    option: str | None = None  # the documented option it chose; None = it matches no option
    mapping: str | None = None
    entities: list[str] = Field(default_factory=list)
    objects: list[str] = Field(default_factory=list)


class GroundingContext(BaseModel):
    question: str
    status: Literal["ok", "not_documented"]
    not_documented: list[str] = Field(default_factory=list)
    pinned: list[PinnedTerm] = Field(default_factory=list)
    entities: list[EntityContext] = Field(default_factory=list)
    join_plan: JoinPlan
    related_joins: list[JoinStep] = Field(default_factory=list)
    metrics: list[MetricContext] = Field(default_factory=list)
    views: list[ViewContext] = Field(default_factory=list)
    procedures: list[ProcedureContext] = Field(default_factory=list)
    examples: list[ExampleContext] = Field(default_factory=list)
    condition_types: list[ConditionTypeContext] = Field(default_factory=list)
    semantic_rules: list[dict[str, str]] = Field(default_factory=list)
    ambiguities: list[AmbiguityContext] = Field(default_factory=list)
    clarifications: list[ClarificationContext] = Field(default_factory=list)
    gaps: list[str] = Field(default_factory=list)
    vector_hits: list[dict[str, Any]] = Field(default_factory=list)  # grounding trace

    @property
    def objects(self) -> set[str]:
        """Every schema object in the context (entities of any role, views, procedures)."""
        return {e.object for e in self.entities} | {v.view for v in self.views} | {p.procedure for p in self.procedures}

    @property
    def core_objects(self) -> set[str]:
        return {e.object for e in self.entities if e.role in ("core", "join")}

    def to_prompt_yaml(self) -> str:
        """Compact YAML for prompts (the JSON copy stays in state for validation and the trace)."""
        data = self.model_dump(mode="json", exclude_none=True, exclude={"vector_hits"})
        return yaml.safe_dump(data, sort_keys=False, allow_unicode=True, width=140)


# --------------------------------------------------------------------------- retriever


class Retriever:
    def __init__(self, onto: Ontology, index: OntologyIndex | None = None, *, max_distance: float = 0.75,
                 top_k: dict[DocType, int] | None = None) -> None:
        self.onto = onto
        self.index = index
        self.intent_index = None
        if index and onto.body.business_intents:
            from fabric_mcp.ontology.intents import IntentIndex

            self.intent_index = IntentIndex.from_catalog(onto.body.business_intents, index.collection)
        self.max_distance = max_distance
        self.top_k = dict(TOP_K if top_k is None else top_k)
        self.graph = get_graph(onto)
        self.example_ranker = HybridRanker({
            str(i): [ex.question, *ex.synonyms]
            for i, ex in enumerate(onto.body.natural_language_examples) if ex in onto.usable_examples
        })
        self.view_ranker = HybridRanker({
            v.view: [humanize(v.view), v.purpose] for _, v in onto.body.all_views
        })
        # synonym phrases as stemmed token tuples (several keys can normalise to the same tuple)
        self._phrases: dict[tuple[str, ...], list[SynonymTarget]] = {}
        for key, targets in onto.synonym_index.items():
            tup = tuple(tokens(key))
            if tup:
                self._phrases.setdefault(tup, []).extend(t for t in targets if t not in self._phrases.get(tup, []))
        self._max_phrase = max((len(k) for k in self._phrases), default=1)
        self._all_columns: dict[str, list[str]] = {}
        for e in onto.body.entities:
            for a in e.attributes:
                self._all_columns.setdefault(a.column, []).append(e.name)

    # ------------------------------------------------------------------ public

    def retrieve(self, question: str, clarifications: Iterable[Any] = ()) -> GroundingContext:
        """``clarifications``: earlier answers as ``{"term", "meaning"}`` dicts or objects with those
        attributes. A clarification that picks a documented ambiguity option pins that option's entities
        and views, exactly as if the question had named them."""
        onto = self.onto
        pins: list[PinnedTerm] = []
        not_documented: list[str] = []
        core: dict[str, list[str]] = {}  # entity -> reasons
        candidates: dict[str, list[str]] = {}
        masked = _COLUMN.sub(" ", _CODE.sub(" ", _OBJECT.sub(" ", question)))
        q_words = _words(masked)  # literal objects/codes/columns are handled separately (1a)
        q_tokens = [_stem(w) for w in q_words]
        q_set = set(tokens(question))

        def add(target: dict[str, list[str]], entity: str, reason: str) -> None:
            target.setdefault(entity, [])
            if reason not in target[entity]:
                target[entity].append(reason)

        # 1a. literal objects, codes, columns -------------------------------------------------------
        literal_views: dict[str, str] = {}
        literal_procs: dict[str, str] = {}
        for m in _OBJECT.finditer(question):
            schema, name = m.group(1), m.group(2)
            obj = onto.canonical_object(f"{schema or 'dbo'}.{name}")
            if obj is None:
                not_documented.append(f"{NOT_DOCUMENTED}: object {m.group(0)} is not in the ontology")
                continue
            ent = onto.entity_by_object.get(obj)
            pins.append(PinnedTerm(term=m.group(0), kind="object", entity=ent.name if ent else None, object=obj))
            if ent:
                add(core, ent.name, f"object {m.group(0)} named")
            elif obj in onto.view_objects:
                literal_views[obj] = f"view {m.group(0)} named"
            else:
                literal_procs[obj] = f"procedure {m.group(0)} named"
        for m in _CODE.finditer(question):
            code = m.group(1).upper()
            info = onto.condition_code_index.get(code)
            if info is None:
                not_documented.append(f"{NOT_DOCUMENTED}: condition type {code} is not documented")
                continue
            pins.append(PinnedTerm(term=m.group(0), kind="condition_code", entity=info.entity, object=info.object,
                                   column=next(iter(info.columns.values()), None)))
            add(core, info.entity, f"condition type {code}")
        # Classification labels are filter values. Keep them in the original
        # question for grounding, without treating them as physical columns.
        field_text = _CLASSIFICATION.sub(" ", question)
        for col in dict.fromkeys(_COLUMN.findall(field_text)):
            if _CODE.fullmatch(col) or _OBJECT.fullmatch(col):
                continue
            owners = self._all_columns.get(col, [])
            if not owners:
                not_documented.append(f"{NOT_DOCUMENTED}: column {col} is not documented")
            elif len(owners) == 1:
                pins.append(PinnedTerm(term=col, kind="column", entity=owners[0],
                                       object=onto.entities[owners[0]].table_name, column=col))
                add(core, owners[0], f"column {col} named")
            else:
                pins.append(PinnedTerm(term=col, kind="column", column=col, strong=False,
                                       candidates=[f"{o}.{col}" for o in owners]))
                for o in owners:
                    add(candidates, o, f"column {col} named (on several entities)")

        # 1b. synonyms (greedy longest match) --------------------------------------------------------
        i = 0
        while i < len(q_tokens):
            for n in range(min(self._max_phrase, len(q_tokens) - i), 0, -1):
                targets = self._phrases.get(tuple(q_tokens[i:i + n]))
                if not targets:
                    continue
                best = min(_rank(t) for t in targets)
                top = [t for t in targets if _rank(t) == best]
                term = " ".join(q_words[i:i + n])
                strong = top[0].source in _SOURCE_STRONG or n >= 2
                ents = sorted({t.entity for t in top})
                if len(ents) == 1:
                    col = next((t.column for t in top if t.column), None)
                    pins.append(PinnedTerm(term=term, kind="synonym", entity=ents[0],
                                           object=onto.entities[ents[0]].table_name, column=col, strong=strong))
                    if strong:  # weak single-word attribute names (quarter, year) stay in the trace only
                        add(core, ents[0], f"term '{term}'")
                else:
                    pins.append(PinnedTerm(term=term, kind="synonym", strong=False,
                                           candidates=[f"{t.entity}.{t.column}" if t.column else t.entity for t in top]))
                    for e in ents:
                        add(candidates, e, f"term '{term}' (ambiguous)")
                i += n
                break
            else:
                i += 1

        # 1c. metric / view / procedure names -------------------------------------------------------
        pinned_metrics = {m.name for m in onto.body.metrics if _name_match(m.name, q_set)}
        pinned_views = dict(literal_views)
        pinned_views |= {v.view: "view name matches the question" for _, v in onto.body.all_views
                         if v.view not in pinned_views and _name_match(v.view, q_set)}
        pinned_procs = dict(literal_procs)
        pinned_procs |= {p.procedure: "procedure name matches the question" for p in onto.body.stored_procedures
                         if p.procedure not in pinned_procs and _name_match(p.procedure, q_set)}
        for name in sorted(pinned_metrics):
            pins.append(PinnedTerm(term=humanize(name), kind="metric"))
        pins += [PinnedTerm(term=humanize(v), kind="view", object=v) for v in pinned_views]
        pins += [PinnedTerm(term=humanize(p), kind="procedure", object=p) for p in pinned_procs]

        # 1d. earlier clarifications ---------------------------------------------------------------
        resolved = [self._clarification(c) for c in clarifications]
        for c in resolved:
            if c.option is None:
                continue
            pins.append(PinnedTerm(term=c.term, kind="clarification", entity=c.entities[0] if len(c.entities) == 1 else None,
                                   candidates=[] if len(c.entities) <= 1 else c.entities))
            for ent in c.entities:
                add(core, ent, f"clarified: {c.term} = {c.option}")
            for obj in c.objects:
                if obj in onto.view_objects:
                    pinned_views.setdefault(obj, f"clarified: {c.term} = {c.option}")
                elif obj in onto.procedure_objects:
                    pinned_procs.setdefault(obj, f"clarified: {c.term} = {c.option}")

        # 2. vector pass ---------------------------------------------------------------------------
        intent_example = None
        if self.index and self.intent_index:
            vector = self.index.embedder.embed_query(question)
            hits = self.index.search(question, self.top_k, self.max_distance, vector=vector)
            route = self.intent_index.match(question, vector, self.max_distance)
            if route:
                evidence = self.intent_index.evidence[route]
                intent_example = ExampleContext(question=evidence["question"], mapping={
                    "analytical_intent_id": route, "business_context_only": evidence})
                for obj in self.intent_index.sources[route]:
                    if obj in onto.entity_by_object:
                        add(candidates, onto.entity_by_object[obj].name, f"business intent {route}")
                    elif obj in onto.view_objects:
                        pinned_views.setdefault(obj, f"business intent {route}")
        else:
            hits = self.index.search(question, self.top_k, self.max_distance) if self.index else []
        vec: dict[str, list[VectorHit]] = {}
        for h in hits:
            vec.setdefault(h.doc_type, []).append(h)

        metric_by_name = {m.name: m for m in onto.body.metrics}
        metric_reasons: dict[str, list[str]] = {n: ["name matches the question"] for n in pinned_metrics}
        for h in vec.get("metric", []):
            metric_reasons.setdefault(h.key, []).append(f"vector match (distance {h.distance:.3f})")
        for name in pinned_metrics:
            for ent in metric_entities(onto, metric_by_name[name]):
                add(core, ent, f"metric {name}")
        for name in metric_reasons.keys() - pinned_metrics:
            for ent in metric_entities(onto, metric_by_name[name]):
                add(candidates, ent, f"metric {name}")

        for h in vec.get("entity", []):  # vector hits are candidates only: they never decide a join on their own
            add(candidates, h.key, f"vector match (distance {h.distance:.3f})")

        examples = [intent_example] if intent_example else []
        example_distances = {h.key: h.distance for h in vec.get("example", [])}
        for key in self.example_ranker.rank(masked, example_distances, max(0, self.top_k.get("example", 0))):
            ex = onto.body.natural_language_examples[int(key)]
            examples.append(ExampleContext(question=ex.question, mapping=ex.mapping.model_dump(mode="json", exclude_none=True, exclude_defaults=True)))
            if ex.mapping.entity in onto.entities:
                add(candidates, ex.mapping.entity, f"example '{ex.question}'")
            if ex.mapping.preferred_view:
                pinned_views.setdefault(ex.mapping.preferred_view, f"example '{ex.question}'")
            if ex.mapping.preferred_procedure:
                pinned_procs.setdefault(ex.mapping.preferred_procedure, f"example '{ex.question}'")

        view_reasons: dict[str, list[str]] = {v: [r] for v, r in pinned_views.items()}
        for name in metric_reasons:
            for v in metric_by_name[name].views:
                view_reasons.setdefault(v, []).append(f"metric {name}")
        distances = {h.key: h.distance for h in vec.get("view", [])}
        for key in self.view_ranker.rank(masked, distances, max(0, self.top_k.get("view", 0))):
            reason = (f"vector match (distance {distances[key]:.3f})" if key in distances
                      else "keyword match on view name or purpose")
            view_reasons.setdefault(key, []).append(reason)
        proc_reasons: dict[str, list[str]] = {p: [r] for p, r in pinned_procs.items()}
        for name in metric_reasons:
            if (p := metric_by_name[name].source_procedure):
                proc_reasons.setdefault(p, []).append(f"metric {name}")
        for h in vec.get("procedure", []):
            proc_reasons.setdefault(h.key, []).append(f"vector match (distance {h.distance:.3f})")

        # 3. expansion -----------------------------------------------------------------------------
        plan = self.graph.find_join_path(core)
        if plan.status == "not_documented" and plan.message:
            not_documented.append(plan.message)
        roles: dict[str, str] = {e: "core" for e in core}
        for e in plan.entities:
            roles.setdefault(e, "join")
        for e in candidates:
            roles.setdefault(e, "candidate")
        reasons = {e: [*core.get(e, []), *candidates.get(e, [])] or ["on the join path"] for e in roles}
        in_plan = {(s.left, s.right) for s in plan.steps} | {(s.right, s.left) for s in plan.steps}
        related = [JoinStep(left=e.source_entity, right=e.target_entity, condition=render_condition(onto, e.condition),
                            relationship=e.relationship, relationship_type=e.relationship_type)
                   for e in self.graph.edges_among(roles) if (e.source_entity, e.target_entity) not in in_plan]

        gaps = list(onto.body.documented_gaps_and_cautions)

        pins = list({(p.term, p.kind, p.entity, p.object, p.column): p for p in pins}.values())
        return GroundingContext(
            question=question,
            status="not_documented" if not_documented else "ok",
            not_documented=list(dict.fromkeys(not_documented)),
            pinned=pins,
            entities=[self._entity(e, roles[e], reasons[e]) for e in _ordered(roles, onto)],
            join_plan=plan,
            related_joins=related,
            metrics=[MetricContext(name=n, definition=metric_by_name[n].model_dump(mode="json", exclude_none=True, exclude_defaults=True),
                                   entities=sorted(metric_entities(onto, metric_by_name[n])), pinned=n in pinned_metrics,
                                   reasons=r) for n, r in metric_reasons.items()],
            views=[self._view(v, r) for v, r in view_reasons.items() if v in onto.view_objects],
            procedures=[self._procedure(p, r) for p, r in proc_reasons.items() if p in onto.procedure_objects],
            examples=examples,
            condition_types=[ConditionTypeContext(code=c.code, meaning=c.meaning, object=c.object, columns=dict(c.columns),
                                                  join_target=str(c.join_target) if c.join_target else None,
                                                  documented_formula=c.documented_formula)
                             for c in onto.condition_code_index.values()],
            semantic_rules=[{"id": r.id, "rule": r.rule} for r in onto.body.semantic_rules],
            ambiguities=self._ambiguities(q_set, {c.topic: c.option for c in resolved if c.option}),
            clarifications=resolved,
            gaps=gaps,
            vector_hits=[{"doc_id": h.doc_id, "distance": round(h.distance, 4)} for h in hits],
        )

    # ------------------------------------------------------------------ builders

    def _entity(self, name: str, role: str, reasons: list[str]) -> EntityContext:
        e = self.onto.entities[name]
        return EntityContext(name=name, object=e.table_name, role=role, description=e.description,
                             default_filter=e.default_filter, keys=e.key_columns, reasons=reasons,
                             columns=[ColumnContext(column=a.column, type=a.type, name=a.name, synonyms=a.synonyms)
                                      for a in e.attributes])

    def _view(self, view: str, reasons: list[str]) -> ViewContext:
        v = next(x for _, x in self.onto.body.all_views if x.view == view)
        cols = self.onto.view_columns.views.get(view)
        return ViewContext(view=view, purpose=v.purpose, queryable=view in self.onto.queryable_views,
                           available_locally=view in self.onto.mirror_objects,
                           columns=[c.name for c in cols.columns] if cols else [], reasons=reasons)

    def _procedure(self, proc: str, reasons: list[str]) -> ProcedureContext:
        p = next(x for x in self.onto.body.stored_procedures if x.procedure == proc)
        sig = self.onto.procedure_signatures.procedures.get(proc)
        return ProcedureContext(procedure=proc, purpose=p.purpose, executable=proc in self.onto.executable_procedures,
                                parameters=[x.name for x in sig.parameters] if sig else [], reasons=reasons)

    def _clarification(self, raw: Any) -> ClarificationContext:
        get = raw.get if isinstance(raw, dict) else (lambda k: getattr(raw, k, None))
        term, meaning = str(get("term") or ""), str(get("meaning") or "")
        term_set, meaning_set = set(tokens(term)), set(tokens(meaning))
        best: tuple[int, str, str, str] | None = None  # (specificity, topic, option, mapping)
        for topic, rule in self.onto.body.ambiguity_resolution.items():
            options = {m.term: m.mapping for m in (*rule.possible_meanings, *rule.possible_roles)}
            if not (set(tokens(topic)) & term_set or any(_phrase_in(o, term_set) for o in options)):
                continue
            for option, mapping in options.items():
                if _phrase_in(option, meaning_set):
                    score = len([w for w in tokens(option) if w not in _STOP])
                    if best is None or score > best[0]:
                        best = (score, topic, option, mapping)
        if best is None:
            return ClarificationContext(term=term, meaning=meaning)
        _, topic, option, mapping = best
        objects = []
        for m in _OBJECT.finditer(mapping):
            obj = self.onto.canonical_object(f"{m.group(1) or 'dbo'}.{m.group(2)}")
            if obj and obj not in self.onto.entity_by_object:
                objects.append(obj)
        return ClarificationContext(term=term, meaning=meaning, topic=topic, option=option, mapping=mapping,
                                    entities=sorted(entities_in_text(self.onto, mapping)), objects=objects)

    def _ambiguities(self, q_set: set[str], clarified: dict[str | None, str] | None = None) -> list[AmbiguityContext]:
        clarified = clarified or {}
        out = []
        for topic, rule in self.onto.body.ambiguity_resolution.items():
            options = {m.term: m.mapping for m in (*rule.possible_meanings, *rule.possible_roles)}
            matched = [t for t in options if _phrase_in(t, q_set)]
            asks = [t for t in rule.ask_or_disambiguate_when if _phrase_in(t, q_set)]
            if set(tokens(topic)) & q_set or matched or asks or topic in clarified:
                out.append(AmbiguityContext(topic=topic, default=rule.default, ask_or_disambiguate_when=rule.ask_or_disambiguate_when,
                                            options=options, matched=matched + asks, clarified=clarified.get(topic)))
        return out


# --------------------------------------------------------------------------- helpers


def _rank(t: SynonymTarget) -> int:
    return {"synonym": 0, "entity_name": 1, "attribute_name": 2}[t.source]


def _name_match(name: str, q_set: set[str]) -> bool:
    """Every significant word of a metric/view/procedure name (at least two) occurs in the question.
    "percent" is optional because questions write "%" or leave it out."""
    words = _name_words(name)
    return len(words) >= 2 and words <= q_set


def _phrase_in(phrase: str, q_set: set[str]) -> bool:
    words = [t for t in tokens(phrase) if t not in _STOP]
    return bool(words) and all(w in q_set for w in words)


def _ordered(roles: dict[str, str], onto: Ontology) -> Iterable[str]:
    order = {"core": 0, "join": 1, "candidate": 2}
    doc = {e.name: i for i, e in enumerate(onto.body.entities)}
    return sorted(roles, key=lambda e: (order[roles[e]], doc[e]))


def retriever_from_settings(settings, onto: Ontology | None = None, *, embedder=None, client=None) -> Retriever:
    """The runtime retriever: opens a working copy of the Chroma index (refusing a stale or foreign one)."""
    from fabric_mcp.llm.factory import embedding_identity, embeddings
    from fabric_mcp.ontology.loader import get_ontology
    from fabric_mcp.ontology.vector_index import readonly_chroma_client

    onto = onto or get_ontology(settings)
    client = client or readonly_chroma_client(settings.resolve(settings.CHROMA_PATH))
    index = OntologyIndex.open(client, settings.CHROMA_COLLECTION, onto, embedder or embeddings(settings),
                               embedding_identity(settings))
    return Retriever(onto, index, max_distance=settings.RETRIEVAL_MAX_DISTANCE)
