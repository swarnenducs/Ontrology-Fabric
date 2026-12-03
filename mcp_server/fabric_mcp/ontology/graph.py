"""Relationship graph and join-path finder (plan.md §4.3).

Nodes are ontology entities; edges are the documented ``relationships`` (default join alternative only,
OI-09) plus the steps of the ``canonical_join_paths``. ``find_join_path`` returns, in order of preference:

1. the smallest part of a **canonical join path** that connects the requested entities, with the path's
   filters that apply to the entities kept;
2. otherwise a shortest connection over documented relationship edges (BFS, greedy tree), carrying the
   edge filters (e.g. ``CONDITION_TYPE = 'ZBGP'`` on the membership bridge).

Edges typed ``many_to_many_bridge``, ``logical_mapping`` or ``many_to_one_temporal_or_latest`` are
flagged for the grounding trace. No edge is ever invented: unconnected entities give
``status = "not_documented"`` with ``NOT_DOCUMENTED: no documented join between X and Y``.
"""
from __future__ import annotations

from collections import deque
from collections.abc import Iterable
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from fabric_mcp.ontology.conditions import ColumnEq, ColumnRef, LiteralEq, ParsedCondition
from fabric_mcp.ontology.loader import CanonicalPath, JoinEdge, Ontology

FLAGGED_TYPES = {
    "many_to_many_bridge": "many-to-many bridge: rows multiply across the bridge; aggregate or DISTINCT as needed",
    "logical_mapping": "logical mapping, not an enforced key: unmatched rows are expected",
    "many_to_one_temporal_or_latest": "temporal/latest join: select the latest documented row per key first",
}


class JoinStep(BaseModel):
    model_config = ConfigDict(frozen=True)

    left: str  # entity names
    right: str
    condition: str  # rendered with schema-qualified table names
    relationship: str | None  # None for a canonical-path step with no matching relationship
    relationship_type: str | None
    flag: str | None = None


class JoinPlan(BaseModel):
    model_config = ConfigDict(frozen=True)

    status: Literal["ok", "not_documented"]
    requested: list[str]
    entities: list[str] = Field(default_factory=list)  # every entity on the plan, requested or bridging
    canonical_path: str | None = None
    steps: list[JoinStep] = Field(default_factory=list)
    filters: list[str] = Field(default_factory=list)
    flags: list[str] = Field(default_factory=list)
    message: str | None = None


# --------------------------------------------------------------------------- rendering


def _ref(onto: Ontology, r: ColumnRef) -> str:
    return f"{onto.entities[r.entity].table_name}.{r.column}" if r.entity in onto.entities else str(r)


def render_predicates(onto: Ontology, preds: Iterable[ColumnEq | LiteralEq]) -> str:
    parts = []
    for p in preds:
        if isinstance(p, ColumnEq):
            parts.append(f"{_ref(onto, p.left)} = {_ref(onto, p.right)}")
        else:
            parts.append(f"{_ref(onto, p.column)} = '{p.value}'")
    return " AND ".join(parts)


def render_condition(onto: Ontology, cond: ParsedCondition) -> str:
    return render_predicates(onto, cond.predicates)


def _pair(a: str, b: str) -> tuple[str, str]:
    return (a, b) if a <= b else (b, a)


def _cond_entities(cond: ParsedCondition) -> frozenset[str]:
    return frozenset(r.entity for r in cond.refs if r.entity)


# --------------------------------------------------------------------------- graph


class OntologyGraph:
    def __init__(self, onto: Ontology) -> None:
        self.onto = onto
        self._adj: dict[str, list[JoinEdge]] = {name: [] for name in onto.entities}
        for e in onto.join_edges:
            if e.is_default and e.source_entity in self._adj and e.target_entity in self._adj:
                self._adj[e.source_entity].append(e)
                if e.target_entity != e.source_entity:
                    self._adj[e.target_entity].append(e)
        self._by_pair: dict[tuple[str, str], JoinEdge] = {}
        for e in onto.join_edges:
            if e.is_default:
                self._by_pair.setdefault(_pair(e.source_entity, e.target_entity), e)

    # ------------------------------------------------------------------ public

    def neighbors(self, entity: str) -> list[str]:
        return sorted({e.target_entity if e.source_entity == entity else e.source_entity for e in self._adj[entity]})

    def edges_among(self, entities: Iterable[str]) -> list[JoinEdge]:
        """Every documented default edge whose two ends are both in ``entities`` (document order)."""
        s = set(entities)
        return [e for e in self.onto.join_edges if e.is_default and e.source_entity in s and e.target_entity in s]

    def find_join_path(self, entities: Iterable[str]) -> JoinPlan:
        requested = sorted(set(entities))
        unknown = [e for e in requested if e not in self.onto.entities]
        if unknown:
            raise ValueError(f"unknown entities: {unknown}")
        if len(requested) < 2:
            return JoinPlan(status="ok", requested=requested, entities=requested)
        plan = self._canonical(requested)
        return plan if plan is not None else self._shortest(requested)

    # ------------------------------------------------------------------ canonical paths

    def _canonical(self, requested: list[str]) -> JoinPlan | None:
        best: tuple[int, int, JoinPlan] | None = None
        for order, path in enumerate(self.onto.canonical_paths):
            plan = self._prune_canonical(path, requested)
            if plan is not None and (best is None or (len(plan.steps), order) < best[:2]):
                best = (len(plan.steps), order, plan)
        return best[2] if best else None

    def _prune_canonical(self, path: CanonicalPath, requested: list[str]) -> JoinPlan | None:
        # group the path's join predicates by entity pair: one step per pair
        groups: dict[tuple[str, str], list[ColumnEq]] = {}
        for cond in path.steps:
            for j in cond.joins:
                if j.left.entity and j.right.entity:
                    groups.setdefault(_pair(j.left.entity, j.right.entity), []).append(j)
        nodes = {e for pair in groups for e in pair}
        if not set(requested) <= nodes:
            return None
        # prune leaves that were not requested until none is left (the documented paths are trees)
        kept = dict(groups)
        changed = True
        while changed:
            changed = False
            degree: dict[str, int] = {}
            for a, b in kept:
                degree[a] = degree.get(a, 0) + 1
                degree[b] = degree.get(b, 0) + 1
            for pair in list(kept):
                leaf = next((n for n in pair if degree[n] == 1 and n not in requested), None)
                if leaf is not None:
                    del kept[pair]
                    changed = True
                    break
        kept_nodes = {e for pair in kept for e in pair}
        if not self._connected(kept_nodes, kept):
            return None
        steps: list[JoinStep] = []
        flags: list[str] = []
        for pair, preds in kept.items():
            edge = self._by_pair.get(pair)
            rtype = edge.relationship_type if edge else None
            flag = FLAGGED_TYPES.get(rtype or "")
            left, right = (preds[0].left.entity, preds[0].right.entity)
            steps.append(JoinStep(left=left, right=right, condition=render_predicates(self.onto, preds),
                                  relationship=edge.relationship if edge else None, relationship_type=rtype, flag=flag))
            if flag:
                flags.append(f"{edge.relationship}: {flag}")
        filters = [render_condition(self.onto, f) for f in path.filters
                   if _cond_entities(f) <= kept_nodes and self._step_filter_applies(path, f, kept)]
        if len(steps) == 1 and not filters and steps[0].relationship is not None:
            return None  # nothing of the path's purpose is left: the plain relationship edge says the same
        return JoinPlan(status="ok", requested=requested, entities=sorted(kept_nodes), canonical_path=path.name,
                        steps=steps, filters=filters, flags=flags)

    def _step_filter_applies(self, path: CanonicalPath, f: ParsedCondition, kept: dict[tuple[str, str], list[ColumnEq]]) -> bool:
        """A filter written *inside* a canonical path (e.g. ``AgreementItem.CONDITION_TYPE = 'ZBGP'``) qualifies
        the join step that follows it; it is kept only when that step is kept. Filters from the path's
        ``filters`` / ``agreement_item_filter`` always apply to their entities."""
        raw = next((p.path for p in self.onto.body.canonical_join_paths if p.name == path.name), [])
        if f.text not in raw:
            return True
        for later in raw[raw.index(f.text) + 1:]:
            step = next((s for s in path.steps if s.text == later), None)
            if step is not None:
                j = step.joins[0]
                return _pair(j.left.entity, j.right.entity) in kept
        return True

    @staticmethod
    def _connected(nodes: set[str], pairs: Iterable[tuple[str, str]]) -> bool:
        if not nodes:
            return False
        adj: dict[str, set[str]] = {n: set() for n in nodes}
        for a, b in pairs:
            adj[a].add(b)
            adj[b].add(a)
        start = next(iter(sorted(nodes)))
        seen, todo = {start}, [start]
        while todo:
            for n in adj[todo.pop()]:
                if n not in seen:
                    seen.add(n)
                    todo.append(n)
        return seen == nodes

    # ------------------------------------------------------------------ BFS over relationships

    def _bfs(self, sources: set[str]) -> dict[str, tuple[str, JoinEdge] | None]:
        prev: dict[str, tuple[str, JoinEdge] | None] = {s: None for s in sources}
        queue = deque(sorted(sources))
        while queue:
            node = queue.popleft()
            for edge in self._adj[node]:
                nxt = edge.target_entity if edge.source_entity == node else edge.source_entity
                if nxt not in prev:
                    prev[nxt] = (node, edge)
                    queue.append(nxt)
        return prev

    def _shortest(self, requested: list[str]) -> JoinPlan:
        tree = {requested[0]}
        used: list[JoinEdge] = []
        remaining = set(requested[1:])
        while remaining:
            prev = self._bfs(tree)
            reachable = sorted((self._depth(prev, n), n) for n in remaining if n in prev)
            if not reachable:
                missing = sorted(remaining)[0]
                return JoinPlan(status="not_documented", requested=requested,
                                message=f"NOT_DOCUMENTED: no documented join between {sorted(tree)[0]} and {missing}")
            _, target = reachable[0]
            node, branch = target, []
            while prev[node] is not None:
                parent, edge = prev[node]
                branch.append(edge)
                tree.add(node)
                node = parent
            used += [e for e in reversed(branch) if e not in used]  # each step attaches to what is joined
            remaining -= tree
        steps, filters, flags = [], [], []
        for e in used:
            flag = FLAGGED_TYPES.get(e.relationship_type)
            steps.append(JoinStep(left=e.source_entity, right=e.target_entity, condition=render_condition(self.onto, e.condition),
                                  relationship=e.relationship, relationship_type=e.relationship_type, flag=flag))
            filters += [render_condition(self.onto, f) for f in e.filters]
            if flag:
                flags.append(f"{e.relationship}: {flag}")
        return JoinPlan(status="ok", requested=requested, entities=sorted(tree), steps=steps,
                        filters=list(dict.fromkeys(filters)), flags=flags)

    @staticmethod
    def _depth(prev: dict[str, tuple[str, JoinEdge] | None], node: str) -> int:
        d = 0
        while prev[node] is not None:
            node = prev[node][0]
            d += 1
        return d


_graphs: dict[int, tuple[Ontology, OntologyGraph]] = {}


def get_graph(onto: Ontology) -> OntologyGraph:
    hit = _graphs.get(id(onto))
    if hit is None or hit[0] is not onto:
        hit = (onto, OntologyGraph(onto))
        _graphs[id(onto)] = hit
    return hit[1]


def find_join_path(entities: Iterable[str], onto: Ontology) -> JoinPlan:
    return get_graph(onto).find_join_path(entities)
