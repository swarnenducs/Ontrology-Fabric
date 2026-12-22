"""Offline routing check. Run from mcp_server with python -m scripts.evaluate_intent_retrieval FILE.yml."""
import argparse
from pathlib import Path

import chromadb
import yaml

from fabric_mcp.ontology.intents import IntentIndex
from tests.support.fake_embeddings import HashEmbeddings

# Handwritten probes, one per v19 intent. These measure route selection only.
PROBES = {
    "LEGACY_SKU_PRICING_ARCHITECTURE_MISALIGNMENT": "Which SKU prices are inconsistent across agreements?",
    "COMPETITOR_DEEPEST_DISCOUNT_AGREEMENT_PRODUCT": "Which rivals drive the deepest discounts?",
    "GROWTH_INCENTIVE_AGREEMENT_TARGET_STATUS": "Are we meeting growth incentive targets?",
    "PRICE_BAND_WIN_RATE_MATERIAL_CHANGE": "How does the win rate vary across pricing bands?",
    "AGREEMENT_PRICE_VS_VALUE_LOSS": "Are losses driven by a price or value disadvantage?",
    "COMPETITOR_PRICE_GAP_BY_PRODUCT_FAMILY": "Show competitor gaps in pricing across product families",
    "ACCOUNT_POTENTIAL_SALES_DECLINE": "Which accounts have declining revenue?",
}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", type=Path)
    args = parser.parse_args()
    intents = yaml.safe_load(args.path.read_text(encoding="utf8"))["ontology"]["analytical_intents"]
    texts = {i["id"]: [i["question"], *(i.get("synonyms") or [])] for i in intents}
    if len(texts) != len(intents) or not PROBES.keys() <= texts.keys():
        parser.error("Expected unique intent IDs including all seven v19 routes.")
    embedder = HashEmbeddings()
    collection = chromadb.EphemeralClient().create_collection(
        "intent-preview", metadata={"hnsw:space": "cosine"}, embedding_function=None)
    collection.add(ids=list(texts), embeddings=embedder.embed_documents([v[0] for v in texts.values()]))
    index = IntentIndex(args.path, chromadb.EphemeralClient(), embedder)
    baseline = hybrid = 0
    for expected, question in PROBES.items():
        result = collection.query(query_embeddings=[embedder.embed_query(question)], n_results=3)
        distances = {k: d for k, d in zip(result["ids"][0], result["distances"][0], strict=True) if d <= .75}
        first = next(iter(distances), None)
        ranked = index.match(question, embedder.embed_query(question), .75)
        baseline += first == expected
        hybrid += ranked == expected
        print(expected, "vector:", first, "hybrid:", ranked)
    controls = ["What is the price?", "Which agreements are expiring next quarter?", "Show sales by customer",
                "List customers", "What is the total revenue last month?", "What is our product price by agreement?"]
    incorrect = [q for q in controls if index.match(q, embedder.embed_query(q), .75)]
    print("Unexpected routes on generic questions", incorrect)
    print(f"Top-1 offline routes: vector {baseline}/{len(PROBES)}, hybrid {hybrid}/{len(PROBES)}")


if __name__ == "__main__":
    main()
