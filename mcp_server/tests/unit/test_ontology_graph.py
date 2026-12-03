"""Join-path finder (fabric_mcp/ontology/graph.py, plan.md §4.3)."""
from __future__ import annotations

from itertools import combinations

import pytest

from fabric_mcp.ontology.graph import find_join_path, get_graph, render_condition, render_predicates
from fabric_mcp.ontology.loader import Ontology, get_ontology

pytestmark = [pytest.mark.env_local, pytest.mark.gate_pr]


@pytest.fixture(scope="module")
def onto() -> Ontology:
    return get_ontology()


@pytest.mark.parametrize("name", ["agreement_to_end_customer", "agreement_product_actuals", "customer_product_sales",
                                  "product_price_cost_benchmark"])
def test_each_canonical_path_is_returned_in_full(onto: Ontology, name: str) -> None:
    path = next(p for p in onto.canonical_paths if p.name == name)
    plan = find_join_path(path.entities, onto)
    assert plan.status == "ok" and plan.canonical_path == name
    joins = {render_predicates(onto, [j]) for s in path.steps for j in s.joins}
    assert {c for s in plan.steps for c in s.condition.split(" AND ")} == joins
    assert set(plan.filters) == {render_condition(onto, f) for f in path.filters}


def test_canonical_filters_are_carried(onto: Ontology) -> None:
    plan = find_join_path(["Agreement", "Customer"], onto)
    assert plan.canonical_path == "agreement_to_end_customer"
    assert plan.entities == ["Agreement", "AgreementItem", "Customer", "Membership"]
    assert plan.filters == ["dbo.fact_agreement_item.CONDITION_TYPE = 'ZBGP'", "dbo.dim_membership.IS_CURRENT = 'Y'",
                            "dbo.dim_customer.IS_CURRENT = 'Y'"]
    assert any("many-to-many bridge" in f for f in plan.flags)
    actuals = find_join_path(["AgreementItem", "Claim"], onto)
    assert actuals.filters == ["dbo.fact_agreement_item.CONDITION_TYPE = 'ZBPR'"]
    assert actuals.steps[0].condition.count(" AND ") == 1  # two predicates, one step


def test_canonical_path_is_pruned_to_what_is_needed(onto: Ontology) -> None:
    plan = find_join_path(["Claim", "Product"], onto)
    assert plan.canonical_path == "customer_product_sales" and len(plan.steps) == 1
    assert plan.filters == ["dbo.dim_product.IS_CURRENT = 'Y'"]  # the customer filter went with the customer


def test_step_filter_goes_with_its_step(onto: Ontology) -> None:
    """ZBGP qualifies the bridge to Membership: joining only header and items must not inherit it."""
    plan = find_join_path(["Agreement", "AgreementItem"], onto)
    assert plan.canonical_path is None and plan.filters == []
    assert plan.steps[0].relationship == "agreement_has_condition_items"


def test_shortest_path_when_no_canonical_path_covers(onto: Ontology) -> None:
    plan = find_join_path(["Claim", "ProductCost", "Product"], onto)
    assert plan.canonical_path is None and len(plan.steps) == 2
    cost = next(s for s in plan.steps if s.right == "ProductCost")
    assert cost.relationship_type == "many_to_one_temporal_or_latest" and "CLAIM_PLANT_ID" in cost.condition
    assert any("latest" in f for f in plan.flags)


def test_bridging_entities_are_added_in_join_order(onto: Ontology) -> None:
    plan = find_join_path(["Claim", "PriceList"], onto)
    assert plan.entities == ["Claim", "PriceList", "Product"]
    assert [s.relationship for s in plan.steps] == ["claim_references_product", "product_has_price_list"]


def test_edge_filter_and_bridge_flag_on_shortest_path(onto: Ontology) -> None:
    plan = find_join_path(["Membership", "Product"], onto)
    assert plan.canonical_path is None
    assert "dbo.fact_agreement_item.CONDITION_TYPE = 'ZBGP'" in plan.filters
    assert any(s.relationship_type == "many_to_many_bridge" for s in plan.steps)


def test_logical_mapping_is_flagged(onto: Ontology) -> None:
    plan = find_join_path(["Product", "MarketBenchmark"], onto)
    assert plan.steps[0].condition == "dbo.dim_product.PROD_ICC_CODE = dbo.gld_clarivate_usdrg_summary.PROD_ID"
    assert plan.steps[0].flag and "logical mapping" in plan.flags[0]


def test_unconnected_entities_are_not_documented(onto: Ontology) -> None:
    plan = find_join_path(["AgreementException", "Claim"], onto)
    assert plan.status == "not_documented" and plan.steps == []
    assert plan.message == "NOT_DOCUMENTED: no documented join between AgreementException and Claim"


def test_single_entity_and_unknown_entity(onto: Ontology) -> None:
    assert find_join_path(["Claim"], onto).steps == []
    with pytest.raises(ValueError, match="unknown entities"):
        find_join_path(["Claim", "dim_agreement_item"], onto)


def test_no_join_is_ever_invented(onto: Ontology) -> None:
    """Every join predicate on every plan, for every pair and triple of entities, is documented."""
    documented = {render_predicates(onto, [j]) for e in onto.join_edges if e.is_default for j in e.condition.joins}
    documented |= {render_predicates(onto, [j]) for p in onto.canonical_paths for s in p.steps for j in s.joins}
    alternative = {render_predicates(onto, [j]) for e in onto.join_edges if not e.is_default for j in e.condition.joins}
    names = sorted(onto.entities)
    for combo in [*combinations(names, 2), *combinations(names, 3)]:
        plan = find_join_path(combo, onto)
        preds = {c for s in plan.steps for c in s.condition.split(" AND ")}
        assert preds <= documented, combo
        assert not preds & alternative, combo  # the trade-org enrichment alternative is never a default join
        assert plan.status == "ok" or "AgreementException" in combo


def test_graph_is_cached_per_ontology(onto: Ontology) -> None:
    assert get_graph(onto) is get_graph(onto)
    assert get_graph(onto).neighbors("Product") == ["AgreementItem", "Claim", "MarketBenchmark", "PriceList", "ProductCost"]
