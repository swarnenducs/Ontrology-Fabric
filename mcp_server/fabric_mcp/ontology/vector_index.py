"""Ontology documents and the Chroma vector index (plan.md §6.1).

One collection (``CHROMA_COLLECTION``, cosine space) with one document per entity, metric, view,
procedure, usable NL example and condition type. Only the text listed in plan §6.1 is embedded; the YAML
snippet and keys are stored as metadata. Retrieval always re-reads definitions from the loaded ontology
(the single source of truth), so the index only decides *which* items are relevant.

Embeddings are computed by the caller's embedder (LangChain ``Embeddings`` interface:
``embed_documents`` / ``embed_query``) and passed to Chroma as vectors, so Chroma's own default
embedding function is never used. The collection metadata records a fingerprint of the documents and the
embedding provider/model; ``OntologyIndex.open`` refuses a stale or foreign index (C12).
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, Protocol

import yaml

from fabric_mcp.ontology.loader import Ontology
from fabric_mcp.ontology.models import Metric

DocType = Literal["entity", "metric", "view", "procedure", "example", "condition_type", "intent"]
DOC_TYPES: tuple[DocType, ...] = ("entity", "metric", "view", "procedure", "example", "condition_type")
INDEX_SCHEMA_VERSION = "1"

_UPPER_IDENT = re.compile(r"\b[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+\b")
_OBJECT_IDENT = re.compile(r"\b(?:dbo\.)?((?:dim|fact|gld|vw|usp)_[A-Za-z0-9_]+)\b")


class Embedder(Protocol):
    def embed_documents(self, texts: list[str]) -> list[list[float]]: ...
    def embed_query(self, text: str) -> list[float]: ...


class IndexNotReadyError(RuntimeError):
    """The Chroma index is missing, stale or built with another embedding model."""


@dataclass(frozen=True)
class OntologyDoc:
    id: str
    doc_type: DocType
    key: str  # entity name, metric name, view/procedure object, example index, condition code
    text: str  # embedded
    metadata: dict[str, Any] = field(default_factory=dict)  # stored, not embedded


@dataclass(frozen=True)
class VectorHit:
    doc_id: str
    doc_type: DocType
    key: str
    distance: float


# --------------------------------------------------------------------------- helpers shared with the retriever


def humanize(identifier: str) -> str:
    """``vw_contracts_expiring_next_quarter`` / ``usp_CPQ_Prompt_MarginAccretive`` -> words."""
    name = identifier.split(".")[-1]
    name = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", name)
    return re.sub(r"[_\s]+", " ", name).strip().lower()


def _snippet(obj: Any) -> str:
    data = obj.model_dump(mode="json", exclude_none=True, exclude_defaults=True, by_alias=True)
    return yaml.safe_dump(data, sort_keys=False, allow_unicode=True, width=120).strip()


def _metric_texts(m: Metric) -> list[str]:
    return [t for t in (m.formula, m.filter, *m.filters, m.exclusion, m.description, m.semantic_note,
                        m.documented_implementation, m.line_value_formula, m.safeguard, *m.status_logic) if t]


def _metric_phrase(name: str) -> str:
    phrase = name.replace("_", " ")
    for suffix in (" per ea", " percent"):
        phrase = phrase.removesuffix(suffix)
    return phrase


def metric_dependencies(onto: Ontology, metric: Metric) -> list[str]:
    """Other metrics this metric's documented text refers to: by name phrase ("Product Cost" ->
    product_cost_per_ea) or by repeating another metric's formula verbatim (gross_margin_percent contains
    gross_profit's ``Net Sales - Product Cost``)."""
    text = " ".join(_metric_texts(metric)).lower()
    deps = []
    for other in onto.body.metrics:
        if other.name == metric.name:
            continue
        phrase = _metric_phrase(other.name)
        if (len(phrase) > 4 and re.search(rf"\b{re.escape(phrase)}\b", text)) or (
                len(other.formula) > 8 and other.formula.lower() in metric.formula.lower()):
            deps.append(other.name)
    return deps


def _unique_column_owners(onto: Ontology) -> dict[str, str]:
    owners: dict[str, set[str]] = {}
    for e in onto.body.entities:
        for a in e.attributes:
            owners.setdefault(a.column, set()).add(e.name)
    return {c: next(iter(es)) for c, es in owners.items() if len(es) == 1}


def entities_in_text(onto: Ontology, text: str) -> set[str]:
    """Entities named in documented text by table name or by a column that exists on one entity only."""
    by_object = {e.object_name.lower(): e.name for e in onto.body.entities}
    found = {by_object[m.group(1).lower()] for m in _OBJECT_IDENT.finditer(text) if m.group(1).lower() in by_object}
    owners = _unique_column_owners(onto)
    found |= {owners[c] for c in _UPPER_IDENT.findall(text) if c in owners}
    return found


def metric_entities(onto: Ontology, metric: Metric, _seen: frozenset[str] = frozenset()) -> set[str]:
    """Entities a metric touches: named directly, or through the metrics it depends on (transitively)."""
    found = entities_in_text(onto, " ".join(_metric_texts(metric)))
    by_name = {m.name: m for m in onto.body.metrics}
    for dep in metric_dependencies(onto, metric):
        if dep not in _seen and dep != metric.name:
            found |= metric_entities(onto, by_name[dep], _seen | {metric.name})
    return found


# --------------------------------------------------------------------------- documents


def build_documents(onto: Ontology) -> list[OntologyDoc]:
    docs: list[OntologyDoc] = []
    body = onto.body
    for e in body.entities:
        attrs = "; ".join(f"{a.name.replace('_', ' ')}" + (f" ({', '.join(a.synonyms)})" if a.synonyms else "")
                          for a in e.attributes)
        text = f"{e.name} entity, table {e.table_name}. {e.description} Synonyms: {', '.join(e.synonyms) or 'none'}. Attributes: {attrs}."
        related = sorted({x.target_entity if x.source_entity == e.name else x.source_entity
                          for x in onto.join_edges if e.name in (x.source_entity, x.target_entity)})
        docs.append(OntologyDoc(f"entity:{e.name}", "entity", e.name, text, {
            "object": e.table_name, "snippet": _snippet(e), "primary_key": str(e.primary_key or ""),
            "business_key": json.dumps(e.business_key), "default_filter": e.default_filter or "",
            "related_entities": json.dumps(related)}))
    for m in body.metrics:
        text = f"Metric {m.name.replace('_', ' ')}: {m.formula}. " + " ".join(
            t for t in (m.description, *m.row_filters, m.exclusion, m.semantic_note) if t)
        docs.append(OntologyDoc(f"metric:{m.name}", "metric", m.name, text.strip(), {
            "snippet": _snippet(m), "entities": json.dumps(sorted(metric_entities(onto, m))),
            "views": json.dumps(m.views), "procedure": m.source_procedure or ""}))
    for group, v in body.all_views:
        text = f"View {humanize(v.view)} ({v.view}): {v.purpose} Category: {group.replace('_', ' ')}."
        cols = onto.view_columns.views.get(v.view)
        docs.append(OntologyDoc(f"view:{v.view}", "view", v.view, text, {
            "snippet": _snippet(v), "group": group, "queryable": v.view in onto.queryable_views,
            "available_locally": v.view in onto.mirror_objects,
            "columns": json.dumps([c.name for c in cols.columns] if cols else [])}))
    for p in body.stored_procedures:
        sig = onto.procedure_signatures.procedures.get(p.procedure)
        docs.append(OntologyDoc(f"procedure:{p.procedure}", "procedure", p.procedure,
                                f"Stored procedure {humanize(p.procedure)} ({p.procedure}): {p.purpose}", {
                                    "snippet": _snippet(p), "executable": p.procedure in onto.executable_procedures,
                                    "parameters": json.dumps([x.name for x in sig.parameters] if sig else [])}))
    for i, ex in enumerate(body.natural_language_examples):
        if ex not in onto.usable_examples:
            continue  # examples naming undocumented objects are never offered (OI-01)
        docs.append(OntologyDoc(f"example:{i}", "example", str(i), ex.question,
                                {"mapping": json.dumps(ex.mapping.model_dump(mode="json", exclude_none=True, exclude_defaults=True))}))
    for ct in body.condition_types:
        info = onto.condition_code_index.get(ct.code)
        docs.append(OntologyDoc(f"condition_type:{ct.code}", "condition_type", ct.code,
                                f"Condition type {ct.code}: {ct.meaning} ({ct.entity})",
                                {"snippet": _snippet(ct), "entity": ct.entity, "object": info.object if info else ""}))
    for route in body.business_intents:
        for i, text in enumerate([route.question, *route.synonyms]):
            docs.append(OntologyDoc(f"intent:{route.id}:{i}", "intent", route.id, text,
                                    {"definition": route.model_dump_json()}))
    return docs


def documents_fingerprint(docs: Sequence[OntologyDoc]) -> str:
    h = hashlib.sha256(INDEX_SCHEMA_VERSION.encode())
    for d in docs:
        h.update(json.dumps([d.id, d.doc_type, d.key, d.text, d.metadata], sort_keys=True, default=str).encode())
    return h.hexdigest()


# --------------------------------------------------------------------------- chroma


def chroma_client(path: Path):
    """A client that reads and writes ``path``. Only the index script (building) should use it on the
    committed index; readers use ``readonly_chroma_client``."""
    import chromadb
    from chromadb.config import Settings as ChromaSettings

    path.mkdir(parents=True, exist_ok=True)
    return chromadb.PersistentClient(path=str(path), settings=ChromaSettings(anonymized_telemetry=False))


def index_fingerprint(path: Path) -> str:
    """SHA-256 over the relative names and bytes of every file of an index folder."""
    h = hashlib.sha256()
    for f in sorted(p for p in path.rglob("*") if p.is_file()):
        h.update(f.relative_to(path).as_posix().encode() + b"\0" + f.read_bytes() + b"\0")
    return h.hexdigest()


def readonly_chroma_client(path: Path, runtime_dir: Path | None = None):
    """Open a private working copy of the index at ``path``; ``path`` itself is never written.

    Chroma rewrites its files even when it only reads (sqlite and HNSW segment files), and the index is
    committed to git, so readers work on a copy in ``runtime_dir`` (default: a ``chroma_runtime`` folder
    next to it, git-ignored). The copy is named after the source fingerprint, so a rebuilt index gets a
    fresh copy and several processes can share one copy of the same index.
    """
    import shutil

    if not path.is_dir() or not any(path.iterdir()):
        return chroma_client(path)  # nothing to protect: an empty/missing index is reported by OntologyIndex.open
    runtime_dir = runtime_dir or path.parent / "chroma_runtime"
    copy = runtime_dir / index_fingerprint(path)[:16]
    if not copy.is_dir():
        runtime_dir.mkdir(parents=True, exist_ok=True)
        staging = runtime_dir / f".{copy.name}.{os.getpid()}.tmp"
        shutil.rmtree(staging, ignore_errors=True)
        shutil.copytree(path, staging)
        try:
            staging.rename(copy)
        except OSError:  # another process finished the same copy first
            shutil.rmtree(staging, ignore_errors=True)
        for old in runtime_dir.iterdir():  # copies of earlier index versions
            if old != copy and not old.name.startswith("."):
                shutil.rmtree(old, ignore_errors=True)
    return chroma_client(copy)


def build_index(onto: Ontology, embedder: Embedder, client, name: str, identity: dict[str, str], *, progress=None):
    """(Re)create the collection from scratch. Returns the collection."""
    docs = build_documents(onto)
    if progress:
        progress("embedding")
    vectors = embedder.embed_documents([d.text for d in docs])
    if len(vectors) != len(docs):
        raise RuntimeError(f"embedder returned {len(vectors)} vectors for {len(docs)} documents")
    if progress:
        progress("indexing")
    try:
        client.delete_collection(name)
    except Exception:  # noqa: BLE001 - chromadb raises different errors per version when it does not exist
        pass
    meta = {"hnsw:space": "cosine", "fingerprint": documents_fingerprint(docs), "doc_count": len(docs),
            "ontology_version": onto.body.version, "schema_version": INDEX_SCHEMA_VERSION, **identity}
    col = client.create_collection(name, metadata=meta, embedding_function=None)
    col.add(ids=[d.id for d in docs], embeddings=vectors, documents=[d.text for d in docs],
            metadatas=[{"doc_type": d.doc_type, "key": d.key, **d.metadata} for d in docs])
    return col


def index_problems(collection_meta: dict[str, Any] | None, onto: Ontology, identity: dict[str, str]) -> list[str]:
    if collection_meta is None:
        return ["the ontology index does not exist"]
    problems = []
    if collection_meta.get("fingerprint") != documents_fingerprint(build_documents(onto)):
        problems.append("the ontology index is stale (the ontology or overlays changed)")
    for k, v in identity.items():
        if collection_meta.get(k) != v:
            problems.append(f"the ontology index was built with {k}={collection_meta.get(k)!r}, but settings say {v!r}")
    return problems


class OntologyIndex:
    """Read side of the vector index. ``open`` checks freshness and the embedding identity first."""

    def __init__(self, collection, embedder: Embedder) -> None:
        self.collection = collection
        self.embedder = embedder

    @classmethod
    def open(cls, client, name: str, onto: Ontology, embedder: Embedder, identity: dict[str, str]) -> OntologyIndex:
        try:
            col = client.get_collection(name, embedding_function=None)
        except Exception:  # noqa: BLE001
            col = None
        problems = index_problems(col.metadata if col is not None else None, onto, identity)
        if problems:
            raise IndexNotReadyError("; ".join(problems) + ": run python scripts/index_ontology_chroma.py")
        return cls(col, embedder)

    def search(self, question: str, top_k: dict[DocType, int], max_distance: float, *, vector=None) -> list[VectorHit]:
        """Per-type top-k, dropping hits farther than ``max_distance`` (cosine distance)."""
        if vector is None:
            vector = self.embedder.embed_query(question)
        hits: list[VectorHit] = []
        for doc_type, k in top_k.items():
            if k <= 0:
                continue
            res = self.collection.query(query_embeddings=[vector], n_results=k, where={"doc_type": doc_type},
                                        include=["metadatas", "distances"])
            for doc_id, meta, dist in zip(res["ids"][0], res["metadatas"][0], res["distances"][0], strict=True):
                if dist <= max_distance:
                    hits.append(VectorHit(doc_id, doc_type, str(meta["key"]), float(dist)))
        return hits


def hits_by_type(hits: Iterable[VectorHit]) -> dict[str, list[VectorHit]]:
    out: dict[str, list[VectorHit]] = {}
    for h in hits:
        out.setdefault(h.doc_type, []).append(h)
    return out
