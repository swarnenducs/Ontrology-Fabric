"""Optional retrieval-only business definitions. Never grant SQL permissions from this index."""
from pathlib import Path

import yaml
from pydantic import BaseModel, Field, TypeAdapter

from fabric_mcp.ontology.models import BusinessIntent
from fabric_mcp.ontology.retriever import HybridRanker, _terms


class Intent(BaseModel):
    id: str = Field(min_length=1)
    question: str = Field(min_length=1)
    synonyms: list[str] = Field(default_factory=list)


def project_intents(rows):
    intents = TypeAdapter(list[Intent]).validate_python(rows)
    if not intents or len({i.id for i in intents}) != len(rows):
        raise ValueError("Expected nonempty analytical intents with unique IDs")
    fields = {"interpretation", "grain", "caution", "cautions", "business_cautions",
              "interpretation_cautions", "material_change_threshold", "decline_flag_semantics",
              "loss_category_rules_in_priority_order", "status_rules", "default_answer_behavior"}
    return [BusinessIntent(**intent.model_dump(), source_objects=row.get("source_objects", []),
                           preferred_view=row.get("preferred_view"),
                           evidence={k: v for k, v in row.items() if k in fields})
            for intent, row in zip(intents, rows, strict=True)]


class IntentIndex:
    @classmethod
    def from_catalog(cls, rows, collection):
        obj = cls.__new__(cls)
        obj.configure(rows, collection)
        return obj

    def configure(self, rows, collection):
        self.routes = {i.id: [i.question, *i.synonyms] for i in rows}
        self.evidence = {i.id: {"question": i.question, **i.evidence} for i in rows}
        self.sources = {i.id: [*i.source_objects, i.preferred_view] for i in rows}
        self.ranker = HybridRanker(self.routes)
        self.collection = collection

    def __init__(self, path: Path, client, embedder):
        body = yaml.safe_load(path.read_text(encoding="utf8"))["ontology"]
        self.configure(project_intents(body["analytical_intents"]),
                       client.create_collection("business-intents", metadata={"hnsw:space": "cosine"},
                                                embedding_function=None))
        phrases = [(key, text) for key, texts in self.routes.items() for text in texts]
        self.collection.add(ids=[str(i) for i in range(len(phrases))],
                            metadatas=[{"key": key, "doc_type": "intent"} for key, _ in phrases],
                            embeddings=embedder.embed_documents([t for _, t in phrases]))

    def match(self, question, vector, max_distance):
        result = self.collection.query(query_embeddings=[vector], n_results=min(10, self.collection.count()),
                                       where={"doc_type": "intent"}, include=["metadatas", "distances"])
        distances = {}
        for meta, d in zip(result["metadatas"][0], result["distances"][0], strict=True):
            if d <= min(max_distance, 0.48):
                distances.setdefault(meta["key"], d)
        ranked = self.ranker.rank(question, distances, 1)
        if not ranked:
            return None
        key = ranked[0]
        # Generic dimensions alone cannot distinguish a business intent.
        generic = _terms("customer sales price pricing revenue product account agreement show list us we")
        specific = _terms(question) - generic
        if distances.get(key, 1) > 0.25 and not any(specific & terms for terms in self.ranker.docs[key]):
            return None
        return key
