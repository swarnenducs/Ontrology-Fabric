"""One verified Chroma record per release. Retrieval never ranks or embeds the question."""
from __future__ import annotations

import hashlib
from pathlib import Path

import yaml
from pydantic import PrivateAttr

from fabric_mcp.ontology.graph import JoinPlan
from fabric_mcp.ontology.loader import repair_split_types
from fabric_mcp.ontology.retriever import GroundingContext, MetricContext, Retriever, tokens
from fabric_mcp.ontology.vector_index import OntologyIndex

RECORD = "ontology"


def clean_document(path: Path) -> str:
    raw = yaml.safe_load(path.read_text(encoding="utf8"))
    # Extended releases retain the complete source alongside the checked SQL catalog.
    if "full_source" in raw:
        raw = yaml.safe_load(raw["full_source"])
    repair_split_types(raw)
    return yaml.safe_dump(raw, sort_keys=False, allow_unicode=True, width=140)


def digest(text):
    return hashlib.sha256(text.encode("utf8")).hexdigest()


def build_document(client, name, path, progress=None):
    if progress:
        progress("document")
    text = clean_document(path)
    if progress:
        progress("indexing")
    collection = client.create_collection(name, embedding_function=None,
                                          metadata={"doc_count": 1, "sha256": digest(text)})
    # Chroma requires a vector with a document. The constant is never queried.
    collection.add(ids=[RECORD], documents=[text], embeddings=[[1.0]])


class FullContext(GroundingContext):
    retrieval_mode: str = "full"
    _document: str = PrivateAttr()

    def to_prompt_yaml(self):
        return self._document


class FullRetriever(Retriever):
    def __init__(self, onto, collection, path):
        super().__init__(onto)
        self.index = OntologyIndex(collection, None)
        self.expected = digest(clean_document(path))
        if collection.count() != 1:
            raise RuntimeError("Expected one ontology record")
        self.read()

    def read(self):
        result = self.index.collection.get(ids=[RECORD], include=["documents"])
        docs = result["documents"]
        if not docs or digest(docs[0]) != self.expected:
            raise RuntimeError("Missing or inconsistent ontology record")
        return docs[0]

    def retrieve(self, question, clarifications=()):
        document = self.read()
        onto = self.onto
        resolved = [self._clarification(c) for c in clarifications]
        ctx = FullContext(
            question=question, status="ok", join_plan=JoinPlan(status="ok", requested=[]),
            entities=[self._entity(e, "candidate", []) for e in onto.entities],
            views=[self._view(v, []) for v in sorted(onto.view_objects)],
            procedures=[self._procedure(p, []) for p in sorted(onto.procedure_objects)],
            metrics=[MetricContext(name=m.name, definition=m.model_dump(mode="json", exclude_none=True),
                                   entities=[], pinned=False) for m in onto.body.metrics],
            semantic_rules=[{"id": r.id, "rule": r.rule} for r in onto.body.semantic_rules],
            clarifications=resolved,
            ambiguities=self._ambiguities(set(tokens(question)), {c.topic: c.option for c in resolved if c.option}))
        access = {"allowed_tables": sorted(onto.table_objects),
                  "queryable_views": sorted(onto.queryable_views), "executable_procedures": sorted(onto.executable_procedures)}
        ctx._document = document + yaml.safe_dump({"runtime_sql_permissions": access}, sort_keys=False)
        return ctx
