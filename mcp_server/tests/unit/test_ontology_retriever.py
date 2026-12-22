"""Retrieval (fabric_mcp/ontology/retriever.py, vector_index.py; plan.md §6). Offline: lexical pass plus a Chroma
index built with deterministic fake embeddings."""
from __future__ import annotations

import json
from pathlib import Path

import chromadb
import pytest
import yaml

from scripts import index_ontology_chroma
from fabric_mcp.config import Settings
from fabric_mcp.ontology.loader import Ontology, get_ontology
from fabric_mcp.ontology.retriever import GroundingContext, Retriever, retriever_from_settings, tokens
from fabric_mcp.ontology.vector_index import (
    IndexNotReadyError,
    OntologyIndex,
    build_documents,
    build_index,
    documents_fingerprint,
    index_fingerprint,
    metric_entities,
)
from tests.support.fake_embeddings import HashEmbeddings

pytestmark = [pytest.mark.env_local, pytest.mark.gate_pr]

IDENTITY = {"embed_provider": "fake", "embed_model": "hash-512"}

# Golden Q1-Q8 (plan.md §12) in APP_ENV=local without the workbook: base tables, views listed as not queryable.
GOLDEN = {
    "Q1": ("What is the agreement price for each product on agreement 0000012345?", {"dbo.fact_agreement_item"}, set()),
    "Q2": ("What was revenue in the last 12 months by agreement and product?", {"dbo.fact_claims"}, set()),
    "Q3": ("Which end customers are covered by agreement 0000012345?",
           {"dbo.dim_agreement_header", "dbo.fact_agreement_item", "dbo.dim_membership", "dbo.dim_customer"}, set()),
    "Q4": ("Gross margin % by franchise for the last 12 months",
           {"dbo.fact_claims", "dbo.dim_product_cost_cogs", "dbo.dim_product"}, set()),
    "Q5": ("How deep are discounts vs list by customer and product?", {"dbo.fact_claims", "dbo.dim_price_list"},
           {"dbo.vw_discount_behaviour_agent"}),
    "Q6": ("Compare our product ASP with competitor ASP", {"dbo.dim_product", "dbo.gld_clarivate_usdrg_summary"}, set()),
    "Q7": ("What are the rebate and admin fee on agreement 0000012347?", {"dbo.fact_agreement_item"}, set()),
    "Q8": ("Which contracts expire next quarter?", {"dbo.dim_agreement_header"}, {"dbo.vw_contracts_expiring_next_quarter"}),
}


@pytest.fixture(scope="module")
def onto() -> Ontology:
    return get_ontology()


@pytest.fixture(scope="module")
def lexical(onto: Ontology) -> Retriever:
    return Retriever(onto)


@pytest.fixture(scope="module")
def client():
    return chromadb.EphemeralClient(settings=chromadb.config.Settings(anonymized_telemetry=False))


@pytest.fixture(scope="module")
def index(onto: Ontology, client) -> OntologyIndex:
    build_index(onto, HashEmbeddings(), client, "test_ontology", IDENTITY)
    return OntologyIndex.open(client, "test_ontology", onto, HashEmbeddings(), IDENTITY)


@pytest.fixture(scope="module")
def full(onto: Ontology, index: OntologyIndex) -> Retriever:
    return Retriever(onto, index)


# --------------------------------------------------------------------------- synonym pinning


def _pin(ctx: GroundingContext, term: str):
    return next(p for p in ctx.pinned if p.term.lower() == term.lower())


def test_pin_cot(lexical: Retriever) -> None:
    p = _pin(lexical.retrieve("Revenue by COT"), "cot")
    assert (p.entity, p.column, p.strong) == ("Membership", "MEM_CLASS_OF_TRADE", True)


def test_pin_sku(lexical: Retriever) -> None:
    ctx = lexical.retrieve("What's the price of SKU 12345?")
    assert _pin(ctx, "sku").entity == "Product" and ctx.core_objects == {"dbo.dim_product"}


def test_pin_condition_code(lexical: Retriever) -> None:
    ctx = lexical.retrieve("Show ZBPR prices for agreement 0000012345")
    p = _pin(ctx, "ZBPR")
    assert (p.kind, p.entity, p.column) == ("condition_code", "AgreementItem", "AGREEMENT_DERIVED_EA_AMOUNT")
    assert "dbo.fact_agreement_item" in ctx.core_objects


def test_longest_match_and_plurals(lexical: Retriever) -> None:
    ctx = lexical.retrieve("List the contract prices for bill-to customers")
    assert _pin(ctx, "contract prices").column == "AGREEMENT_DERIVED_EA_AMOUNT"
    assert _pin(ctx, "bill to customers").entity == "Customer"
    assert tokens("expires expiring expire") == ["expir"] * 3


def test_weak_attribute_names_do_not_add_entities(lexical: Retriever) -> None:
    ctx = lexical.retrieve("Which contracts expire next quarter?")
    assert not _pin(ctx, "quarter").strong
    assert "dbo.gld_clarivate_usdrg_summary" not in ctx.objects


def test_classification_labels_are_values(lexical: Retriever) -> None:
    ctx = lexical.retrieve(
        "Show CHURN_RATE for claims classified as LOW_PRICE_RISK, CHARGEBACK_RISK, or LOW_REVENUE_RISK."
    )
    assert any("column CHURN_RATE" in reason for reason in ctx.not_documented)
    assert all("_RISK" not in reason for reason in ctx.not_documented)


def test_literal_object_and_column(lexical: Retriever) -> None:
    ctx = lexical.retrieve("Sum CLAIM_SUB_TOTAL_2 from dbo.fact_claims")
    assert {p.kind for p in ctx.pinned} >= {"object", "column"} and ctx.core_objects == {"dbo.fact_claims"}
    shared = _pin(lexical.retrieve("Group by PROD_NUM"), "PROD_NUM")
    assert not shared.strong and len(shared.candidates) > 1  # on several entities: never decides a join


@pytest.mark.parametrize("question, fragment", [
    ("Join claims to dim_agreement_item", "object dim_agreement_item is not in the ontology"),
    ("Show ZBXX conditions", "condition type ZBXX is not documented"),
    ("Sum CHURN_RATE by rep", "column CHURN_RATE is not documented"),
])
def test_undocumented_references(lexical: Retriever, question: str, fragment: str) -> None:
    ctx = lexical.retrieve(question)
    assert ctx.status == "not_documented" and any(fragment in r for r in ctx.not_documented)


@pytest.mark.parametrize("meaning, entity_object, view", [
    ("agreement price", "dbo.fact_agreement_item", None),
    ("realized price or ASP", "dbo.fact_claims", None),
    ("list price", "dbo.dim_price_list", None),
    ("the Base-6 price", None, "dbo.vw_base6_price"),
])
def test_clarification_pins_the_chosen_option(lexical: Retriever, meaning: str, entity_object: str | None,
                                              view: str | None) -> None:
    question = "What's the price of SKU 12345?"
    before = lexical.retrieve(question)
    after = lexical.retrieve(question, [{"term": "price", "meaning": meaning}])
    (c,) = after.clarifications
    assert c.topic == "price" and c.option and c.mapping
    amb = next(a for a in after.ambiguities if a.topic == "price")
    assert amb.clarified == c.option and next(a for a in before.ambiguities if a.topic == "price").clarified is None
    if entity_object:
        assert entity_object not in before.core_objects and entity_object in after.core_objects
    if view:
        assert view in {v.view for v in after.views} and view not in {v.view for v in before.views}
    assert any(p.kind == "clarification" for p in after.pinned)


def test_unmatched_clarification_is_recorded_but_pins_nothing(lexical: Retriever) -> None:
    question = "What's the price of SKU 12345?"
    after = lexical.retrieve(question, [{"term": "price", "meaning": "whatever the boss said"}])
    assert after.clarifications[0].option is None
    assert after.objects == lexical.retrieve(question).objects
    assert all(p.kind != "clarification" for p in after.pinned)


def test_undocumented_object_does_not_pin_its_words(lexical: Retriever) -> None:
    ctx = lexical.retrieve("Join claims to dim_agreement_item")
    assert "dbo.fact_agreement_item" not in ctx.objects  # "agreement item" inside the name is not a synonym hit


def test_unconnected_entities_are_not_documented(lexical: Retriever) -> None:
    ctx = lexical.retrieve("Join dim_agreement_exception with fact_claims")
    assert ctx.status == "not_documented" and "no documented join" in ctx.not_documented[0]


# --------------------------------------------------------------------------- always injected


@pytest.mark.parametrize("question", ["hello", "What is the agreement price for SKU 1?", "Show churn rate by sales rep"])
def test_always_injected_sections(onto: Ontology, lexical: Retriever, full: Retriever, question: str) -> None:
    for r in (lexical, full):
        ctx = r.retrieve(question)
        assert [x["id"] for x in ctx.semantic_rules] == [x.id for x in onto.body.semantic_rules]
        assert {c.code for c in ctx.condition_types} == {"ZBPR", "ZBGP", "ZBDT", "ZBCT", "ZBRP", "ZBTR", "ZBIP", "ZBBP"}
        assert ctx.gaps == onto.body.documented_gaps_and_cautions


def test_relevant_ambiguity_blocks(lexical: Retriever) -> None:
    unresolved = lexical.retrieve("What's the price of SKU 12345?")
    price = next(a for a in unresolved.ambiguities if a.topic == "price")
    assert price.matched == [] and "list price" in price.options  # nothing chosen: the workflow should clarify
    resolved = lexical.retrieve("What is the agreement price for each product on agreement 0000012345?")
    assert next(a for a in resolved.ambiguities if a.topic == "price").matched == ["agreement price"]
    assert next(a for a in lexical.retrieve("net revenue by product").ambiguities if a.topic == "revenue").matched == ["net revenue"]
    assert lexical.retrieve("Which contracts expire next quarter?").ambiguities == []


# --------------------------------------------------------------------------- golden Q1-Q8


@pytest.mark.parametrize("qid", sorted(GOLDEN))
@pytest.mark.parametrize("mode", ["lexical", "vector"])
def test_golden_grounding_contains_expected_objects(qid: str, mode: str, lexical: Retriever, full: Retriever) -> None:
    question, tables, views = GOLDEN[qid]
    ctx = (lexical if mode == "lexical" else full).retrieve(question)
    assert ctx.status == "ok", ctx.not_documented
    assert tables <= ctx.core_objects, (qid, sorted(ctx.core_objects))
    assert views <= ctx.objects
    assert ctx.join_plan.status == "ok"


def test_golden_join_details(lexical: Retriever) -> None:
    q3 = lexical.retrieve(GOLDEN["Q3"][0]).join_plan
    assert q3.canonical_path == "agreement_to_end_customer" and "dbo.dim_customer.IS_CURRENT = 'Y'" in q3.filters
    q4 = lexical.retrieve(GOLDEN["Q4"][0]).join_plan
    assert any(s.relationship == "claim_uses_product_cost_by_plant" for s in q4.steps)
    q6 = lexical.retrieve(GOLDEN["Q6"][0]).join_plan
    assert any("logical mapping" in f for f in q6.flags)


def test_views_and_procedures_are_not_usable_without_the_workbook(full: Retriever) -> None:
    ctx = full.retrieve("Which contracts expire next quarter?")
    v = next(v for v in ctx.views if v.view == "dbo.vw_contracts_expiring_next_quarter")
    assert not v.queryable and not v.available_locally and v.columns == []
    q9 = full.retrieve("Is this deal margin accretive?")  # identical to a documented example
    p = next(p for p in q9.procedures if p.procedure == "dbo.usp_CPQ_Prompt_MarginAccretive")
    assert not p.executable and any("example" in r for r in p.reasons)


@pytest.mark.parametrize("question", [q for q, _, _ in GOLDEN.values()] + ["Show churn rate by sales rep", "hello"])
def test_context_never_invents_objects(onto: Ontology, full: Retriever, question: str) -> None:
    ctx = full.retrieve(question)
    assert ctx.objects <= onto.object_allowlist | onto.procedure_objects
    for e in ctx.entities:
        assert {c.column for c in e.columns} == set(onto.entities[e.name].columns)


def test_prompt_yaml_and_json_round_trip(full: Retriever) -> None:
    ctx = full.retrieve(GOLDEN["Q4"][0])
    data = yaml.safe_load(ctx.to_prompt_yaml())
    assert data["question"] == ctx.question and "vector_hits" not in data
    assert GroundingContext.model_validate_json(ctx.model_dump_json()) == ctx
    assert ctx.vector_hits  # kept for the grounding trace


# --------------------------------------------------------------------------- index


def test_documents_cover_the_ontology(onto: Ontology) -> None:
    docs = build_documents(onto)
    by_type = {t: [d for d in docs if d.doc_type == t] for t in ("entity", "metric", "view", "procedure", "example", "condition_type")}
    assert len(by_type["entity"]) == len(onto.entities)
    assert len(by_type["metric"]) == len(onto.body.metrics)
    assert len(by_type["view"]) == len(onto.view_objects) and len(by_type["procedure"]) == len(onto.procedure_objects)
    assert len(by_type["example"]) == len(onto.usable_examples)  # examples naming undocumented objects are skipped
    assert len(by_type["condition_type"]) == 8
    assert len({d.id for d in docs}) == len(docs)


def test_metric_entities_follow_documented_dependencies(onto: Ontology) -> None:
    by = {m.name: m for m in onto.body.metrics}
    assert metric_entities(onto, by["gross_margin_percent"]) == {"Claim", "ProductCost"}  # via gross_profit's formula
    assert metric_entities(onto, by["discount_percent_vs_list"]) == {"Claim", "PriceList"}
    assert metric_entities(onto, by["agreement_rebate_percent"]) == {"AgreementItem"}
    assert metric_entities(onto, by["target_price"]) == set()  # procedure-only metric: nothing invented


def test_search_respects_type_k_and_distance(index: OntologyIndex) -> None:
    hits = index.search("Which contracts expire next quarter?", {"view": 3, "entity": 0}, 2.0)
    assert len(hits) == 3 and {h.doc_type for h in hits} == {"view"}
    assert hits[0].key == "dbo.vw_contracts_expiring_next_quarter"
    assert index.search("Which contracts expire next quarter?", {"view": 3}, 1e-6) == []


def test_index_refuses_stale_or_foreign(onto: Ontology, client) -> None:
    build_index(onto, HashEmbeddings(), client, "test_stale", IDENTITY)
    with pytest.raises(IndexNotReadyError, match="embed_model"):
        OntologyIndex.open(client, "test_stale", onto, HashEmbeddings(), {**IDENTITY, "embed_model": "other"})
    col = client.get_collection("test_stale")
    col.modify(metadata={**{k: v for k, v in col.metadata.items() if k != "hnsw:space"}, "fingerprint": "old"})
    with pytest.raises(IndexNotReadyError, match="stale"):
        OntologyIndex.open(client, "test_stale", onto, HashEmbeddings(), IDENTITY)
    with pytest.raises(IndexNotReadyError, match="does not exist"):
        OntologyIndex.open(client, "test_missing", onto, HashEmbeddings(), IDENTITY)


def test_fingerprint_changes_with_documents(onto: Ontology) -> None:
    docs = build_documents(onto)
    assert documents_fingerprint(docs) == documents_fingerprint(build_documents(onto))
    assert documents_fingerprint(docs[:-1]) != documents_fingerprint(docs)


# --------------------------------------------------------------------------- script + settings wiring


@pytest.fixture
def chroma_settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Settings:
    s = Settings(_env_file=None, APP_ENV="local", CHROMA_PATH=tmp_path / "chroma",
                 EMBED_PROVIDER="openai", EMBED_MODEL="fake-model")
    monkeypatch.setattr("fabric_mcp.config.get_settings", lambda: s)
    return s


def test_index_script_check_build_and_reuse(chroma_settings: Settings, capsys: pytest.CaptureFixture[str]) -> None:
    emb = HashEmbeddings()
    assert index_ontology_chroma.main(["--check"], embedder=emb) == 1
    capsys.readouterr()
    assert index_ontology_chroma.main([], embedder=emb) == 0
    out = capsys.readouterr().out
    assert f"indexed {len(build_documents(get_ontology()))} documents" in out and "(openai:fake-model)" in out
    assert index_ontology_chroma.main(["--check"], embedder=emb) == 0
    calls = emb.calls
    assert index_ontology_chroma.main([], embedder=emb) == 0 and emb.calls == calls  # current: no re-embedding
    assert index_ontology_chroma.main(["--force"], embedder=emb) == 0 and emb.calls == calls + 1
    r = retriever_from_settings(chroma_settings, embedder=emb)
    assert r.max_distance == chroma_settings.RETRIEVAL_MAX_DISTANCE and r.index is not None
    assert "dbo.fact_agreement_item" in r.retrieve(GOLDEN["Q1"][0]).core_objects


def test_reading_never_writes_the_committed_index(chroma_settings: Settings) -> None:
    """The index is committed to git and Chroma rewrites files it opens: readers must use a working copy."""
    emb = HashEmbeddings()
    assert index_ontology_chroma.main([], embedder=emb) == 0
    path = chroma_settings.resolve(chroma_settings.CHROMA_PATH)
    before = index_fingerprint(path)
    for _ in range(2):
        assert index_ontology_chroma.main(["--check"], embedder=emb) == 0
        r = retriever_from_settings(chroma_settings, embedder=emb)
        assert r.retrieve(GOLDEN["Q1"][0]).vector_hits
    assert index_fingerprint(path) == before
    copies = [c for c in (path.parent / "chroma_runtime").iterdir() if not c.name.startswith(".")]
    assert [c.name for c in copies] == [before[:16]]  # one shared copy, named after the source


def test_retriever_refuses_missing_index(chroma_settings: Settings) -> None:
    with pytest.raises(IndexNotReadyError, match="index_ontology_chroma"):
        retriever_from_settings(chroma_settings, embedder=HashEmbeddings())


def test_chroma_metadata_is_json_safe(onto: Ontology) -> None:
    for d in build_documents(onto):
        for k, v in d.metadata.items():
            assert isinstance(v, str | int | float | bool), (d.id, k)
            if k in ("entities", "views", "columns", "parameters", "related_entities", "mapping"):
                json.loads(v)


def test_compound_view_match_without_vector_hit(lexical: Retriever) -> None:
    ctx = lexical.retrieve("Where are we underpenetrated in this account on product level?")
    view = next(v for v in ctx.views if v.view == "dbo.vw_under_penetration")
    assert not view.queryable
    assert not lexical.retrieve("Show products").views


def test_hybrid_ranking_respects_budget_and_catalog() -> None:
    from fabric_mcp.ontology.retriever import HybridRanker

    ranker = HybridRanker({"sales": ["sales decline", "declining account revenue"],
                           "pricing": ["competitor pricing"]})
    assert ranker.rank("accounts with declining revenue", {"pricing": .5, "unknown": 0}, 1) == ["sales"]
    assert ranker.rank("sales decline", {}, 0) == []
    assert ranker.rank("sales", {}, 2) == []


def test_intent_context_is_retrieval_only(tmp_path, full: Retriever) -> None:
    from fabric_mcp.ontology.intents import IntentIndex

    source = tmp_path / "routes.yml"
    source.write_text(yaml.safe_dump({"ontology": {"analytical_intents": [{
        "id": "decline", "question": "Which accounts show sales decline?",
        "synonyms": ["stopped buying accounts"], "grain": "account",
        "preferred_view": "dbo.vw_unknown", "canonical_sql": "SELECT secret FROM unknown",
    }]}}))
    retriever = Retriever(full.onto, full.index)
    retriever.intent_index = IntentIndex(source, chromadb.PersistentClient(path=str(tmp_path / "db")),
                                        full.index.embedder)
    ctx = retriever.retrieve("stopped buying accounts")
    assert ctx.examples[0].mapping["business_context_only"]["grain"] == "account"
    assert "dbo.vw_unknown" not in ctx.objects
    assert "SELECT secret" not in ctx.to_prompt_yaml()
    assert not any("analytical_intent_id" in ex.mapping for ex in retriever.retrieve("Show sales by customer").examples)
