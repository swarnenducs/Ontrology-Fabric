"""Build the Chroma index of the ontology (plan.md §6.1).

One document per entity, metric, view, procedure, usable NL example and condition type, embedded with the
configured embedding model (EMBED_PROVIDER / EMBED_MODEL). The collection is rebuilt from scratch, and its
metadata records a fingerprint of the documents and the embedding identity so the retriever can refuse a
stale or foreign index.

Usage:
    python scripts/index_ontology_chroma.py           # rebuild when stale or missing
    python scripts/index_ontology_chroma.py --force   # always rebuild
    python scripts/index_ontology_chroma.py --check   # exit 1 if the index is stale or missing (no API calls)
"""
from __future__ import annotations

import argparse
import sys
from collections import Counter
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fabric_mcp.ontology.loader import get_ontology  # noqa: E402
from fabric_mcp.ontology.vector_index import (  # noqa: E402
    build_documents,
    build_index,
    chroma_client,
    index_problems,
    readonly_chroma_client,
)


def _collection_meta(client, name: str):
    try:
        return client.get_collection(name, embedding_function=None).metadata
    except Exception:  # noqa: BLE001 - "does not exist" differs between chromadb versions
        return None


def main(argv: list[str] | None = None, *, embedder=None) -> int:
    from fabric_mcp.config import get_settings
    from fabric_mcp.llm.factory import embedding_identity, embeddings

    settings = get_settings()
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="report whether the index is current; build nothing")
    mode.add_argument("--force", action="store_true", help="rebuild even if the index is current")
    args = parser.parse_args(argv)

    onto = get_ontology(settings)
    path = settings.resolve(settings.CHROMA_PATH)
    name = settings.CHROMA_COLLECTION
    identity = embedding_identity(settings)
    # checking reads a working copy: Chroma rewrites files it opens, and the index is committed to git
    problems = index_problems(_collection_meta(readonly_chroma_client(path), name), onto, identity)

    if args.check:
        if problems:
            print("index NOT current: " + "; ".join(problems))
            return 1
        print(f"index current: {path} / {name}")
        return 0
    if not problems and not args.force:
        print(f"index already current: {path} / {name} (use --force to rebuild)")
        return 0

    col = build_index(onto, embedder or embeddings(settings), chroma_client(path), name, identity)
    counts = Counter(d.doc_type for d in build_documents(onto))
    print(f"indexed {col.count()} documents into {path} / {name} "
          f"({identity['embed_provider']}:{identity['embed_model']})")
    for doc_type, n in sorted(counts.items()):
        print(f"  {doc_type:16s} {n:>4d}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
