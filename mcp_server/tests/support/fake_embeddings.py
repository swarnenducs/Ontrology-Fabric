"""Deterministic offline embeddings for retrieval tests (no API calls).

Hashed bag of stemmed words plus word bigrams, L2-normalised: texts that share words are close in cosine
space, identical texts have distance 0. Implements the LangChain ``Embeddings`` methods the index uses.
"""
from __future__ import annotations

import hashlib
import math

from fabric_mcp.ontology.retriever import tokens


class HashEmbeddings:
    def __init__(self, dim: int = 512) -> None:
        self.dim = dim
        self.calls = 0

    def _vector(self, text: str) -> list[float]:
        words = tokens(text)
        feats = words + [f"{a}_{b}" for a, b in zip(words, words[1:], strict=False)]
        v = [0.0] * self.dim
        for f in feats:
            h = int.from_bytes(hashlib.sha256(f.encode()).digest()[:8], "big")
            v[h % self.dim] += 1.0 if (h >> 63) == 0 else -1.0
        norm = math.sqrt(sum(x * x for x in v)) or 1.0
        return [x / norm for x in v]

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        self.calls += 1
        return [self._vector(t) for t in texts]

    def embed_query(self, text: str) -> list[float]:
        self.calls += 1
        return self._vector(text)
