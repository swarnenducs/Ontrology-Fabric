"""Loader: allowlists, synonym index, condition-code index, overlay merge, join lookups (plan.md §4.1)."""
from __future__ import annotations

from pathlib import Path

import pytest

from fabric_mcp.ontology.loader import (
    Ontology,
    OntologyIntegrityError,
    OntologyLoadError,
    get_ontology,
    load_ontology,
    repair_split_types,
)
from tests.support.ontology_files import (
    REAL_ONTOLOGY,
    REAL_OVERLAYS,
    REAL_WAIVERS,
    entity,
    raw_ontology,
    write_files,
)

pytestmark = [pytest.mark.env_local, pytest.mark.gate_pr]


@pytest.fixture(scope="module")
def onto() -> Ontology:
    return load_ontology(REAL_ONTOLOGY, REAL_OVERLAYS, REAL_WAIVERS)


def _load(files) -> Ontology:
    return load_ontology(files.ontology, files.overlays, files.waivers)


# --------------------------------------------------------------------------- allowlists


def test_object_allowlist_is_11_tables_plus_37_views(onto: Ontology) -> None:
    assert len(onto.table_objects) == 11  # C1: all entities, not "10"
    assert len(onto.view_objects) == 37
    assert onto.object_allowlist == onto.table_objects | onto.view_objects
    assert len(onto.procedure_objects) == 10
    assert not (onto.procedure_objects & onto.object_allowlist)


def test_allowlist_preserves_case_and_excludes_undocumented_objects(onto: Ontology) -> None:
    assert "dbo.VW_CLAIMS_12_MONTHS" in onto.object_allowlist
    assert "dbo.vw_claims_12_months" not in onto.object_allowlist
    for undocumented in (
        "dbo.vw_customer_type_price_consistency_agent",  # OI-01
        "dbo.vw_AgentView_ComplianceShortfall_PriceOffse",  # OI-04
        "dbo.vw_customer_revenue",  # OI-19
        "dbo.dim_agreement_item",  # documented gap
    ):
        assert undocumented not in onto.object_allowlist


def test_table_columns_are_typed_attributes_only(onto: Ontology) -> None:
    cols = onto.column_allowlist["dbo.dim_customer"]
    assert "CUSTOMER_NUM" in cols and "IS_CURRENT" in cols
    assert "CUSTOMER_KEY" not in cols  # C2: named as a key, never typed
    assert "AGREEMENT_KEY" in onto.column_allowlist["dbo.dim_agreement_header"]  # the one typed key
    assert onto.column_allowlist["dbo.fact_claims"] == frozenset(a.column for a in onto.entities["Claim"].attributes)


def test_views_have_no_columns_and_procedures_are_not_executable_without_workbook(onto: Ontology) -> None:
    assert not (onto.view_objects & set(onto.column_allowlist))
    assert onto.queryable_views == frozenset()
    assert onto.executable_procedures == frozenset()


def test_mirror_objects_are_the_11_tables(onto: Ontology) -> None:
    assert onto.mirror_objects == onto.table_objects


def test_split_decimal_types_are_repaired(onto: Ontology) -> None:
    assert onto.column_types["dbo.dim_product"]["PROD_EACH_PER_UOM"] == "decimal(18,6)"
    assert onto.column_types["dbo.gld_clarivate_usdrg_summary"]["UNSPSC_CODE"] == "numeric(10,0)"
    assert onto.column_types["dbo.fact_claims"]["CLAIM_SUB_TOTAL_2"] == "decimal(18,6)"


def test_canonical_object_lookup(onto: Ontology) -> None:
    assert onto.canonical_object("DBO.DIM_CUSTOMER") == "dbo.dim_customer"
    assert onto.canonical_object("dbo.usp_customer_selection") == "dbo.usp_customer_selection"
    assert onto.canonical_object("dbo.nope") is None


# --------------------------------------------------------------------------- synonyms and codes


def test_synonyms_from_plan_examples(onto: Ontology) -> None:
    (t,) = onto.lookup_term("Contract Price")
    assert (t.object, t.column) == ("dbo.fact_agreement_item", "AGREEMENT_DERIVED_EA_AMOUNT")
    (t,) = onto.lookup_term("COT")
    assert (t.object, t.column) == ("dbo.dim_membership", "MEM_CLASS_OF_TRADE")
    assert onto.lookup_term("account")[0].entity == "Customer"
    assert onto.lookup_term("unknown business term") == ()


def test_ambiguous_term_ranks_explicit_synonym_first(onto: Ontology) -> None:
    targets = onto.lookup_term("revenue")
    assert "revenue" in onto.ambiguous_terms
    assert (targets[0].column, targets[0].source) == ("CLAIM_SUB_TOTAL_2", "synonym")
    assert any(t.entity == "MarketBenchmark" for t in targets[1:])


def test_condition_code_index(onto: Ontology) -> None:
    idx = onto.condition_code_index
    assert sorted(idx) == ["ZBBP", "ZBCT", "ZBDT", "ZBGP", "ZBIP", "ZBPR", "ZBRP", "ZBTR"]
    assert idx["ZBPR"].columns == {"price": "AGREEMENT_DERIVED_EA_AMOUNT"}
    assert (idx["ZBIP"].entity, idx["ZBIP"].object) == ("PriceList", "dbo.dim_price_list")
    assert (idx["ZBGP"].join_target.entity, idx["ZBGP"].join_target.column) == ("Membership", "TRADE_ORG")
    assert idx["ZBRP"].documented_formula and not idx["ZBRP"].columns


# --------------------------------------------------------------------------- joins and examples


def test_membership_alternative_join_is_not_default(onto: Ontology) -> None:
    edges = [e for e in onto.join_edges if e.relationship == "membership_references_customer"]
    assert [e.is_default for e in edges] == [True, False]
    assert edges[0].condition.joins[0].left.column == "CUSTOMER_NUM"
    assert edges[1].condition.annotation == "for trade-organization enrichment"


def test_optional_sales_org_condition_is_kept_apart(onto: Ontology) -> None:
    (edge,) = [e for e in onto.join_edges if e.relationship == "claim_references_product"]
    assert len(edge.condition.joins) == 1  # the default join does not include the optional condition
    (opt,) = edge.optional_conditions
    assert opt.annotation == "when documented by the selected view"


def test_edge_filter_on_zbgp_bridge(onto: Ontology) -> None:
    (edge,) = [e for e in onto.join_edges if e.relationship == "agreement_membership_condition_references_trade_org"]
    (flt,) = edge.filters[0].filters
    assert (flt.column.column, flt.value) == ("CONDITION_TYPE", "ZBGP")


def test_canonical_paths_split_joins_and_filters(onto: Ontology) -> None:
    paths = {p.name: p for p in onto.canonical_paths}
    a2c = paths["agreement_to_end_customer"]
    assert len(a2c.steps) == 3 and a2c.entities == {"Agreement", "AgreementItem", "Membership", "Customer"}
    assert {(f.filters[0].column.entity, f.filters[0].value) for f in a2c.filters} == {
        ("AgreementItem", "ZBGP"), ("Membership", "Y"), ("Customer", "Y")}
    actuals = paths["agreement_product_actuals"]
    assert [(f.filters[0].column.entity, f.filters[0].column.column, f.filters[0].value) for f in actuals.filters] == [
        ("AgreementItem", "CONDITION_TYPE", "ZBPR")]


def test_examples_with_undocumented_objects_are_not_usable(onto: Ontology) -> None:
    questions = [e.question for e in onto.usable_examples]
    assert len(questions) == 4
    assert "Are we pricing consistently by customer type?" not in questions  # OI-01


# --------------------------------------------------------------------------- load errors


def test_missing_overlay_fails_loudly(tmp_path: Path) -> None:
    files = write_files(tmp_path)
    (files.overlays / "view_columns.yml").unlink()
    with pytest.raises(OntologyLoadError, match="extract_workbook_overlays"):
        _load(files)


def test_missing_ontology_fails_loudly(tmp_path: Path) -> None:
    files = write_files(tmp_path)
    files.ontology.unlink()
    with pytest.raises(OntologyLoadError, match="extract_ontology_yaml"):
        _load(files)


def test_unknown_ontology_key_is_rejected(tmp_path: Path) -> None:
    raw = raw_ontology()
    entity(raw, "Customer")["primary_keys"] = "CUSTOMER_KEY"  # typo'd key must not be ignored
    with pytest.raises(OntologyLoadError, match="primary_keys"):
        _load(write_files(tmp_path, raw))


def test_unwaived_findings_raise_at_load(tmp_path: Path) -> None:
    with pytest.raises(OntologyIntegrityError) as exc:
        _load(write_files(tmp_path, waivers={"waivers": []}))
    assert not exc.value.report.ok
    assert "UNWAIVED" in str(exc.value)


def test_enforce_false_returns_report(tmp_path: Path) -> None:
    files = write_files(tmp_path, waivers={"waivers": []})
    onto = load_ontology(files.ontology, files.overlays, files.waivers, enforce=False)
    assert onto.integrity.unwaived and not onto.integrity.ok


def test_get_ontology_uses_settings_and_caches(local_settings) -> None:
    a = get_ontology(local_settings)  # default ONTOLOGY_PATH / OVERLAYS_DIR / waivers = the repo files
    assert a is get_ontology(local_settings)
    assert a.integrity.ok


# --------------------------------------------------------------------------- split-type repair


def test_repair_split_types_only_touches_the_exact_pattern() -> None:
    raw = {"ontology": {"entities": [{"name": "E", "attributes": [
        {"name": "a", "column": "A", "type": "decimal(18", "6)": None},
        {"name": "b", "column": "B", "type": "varchar(10)"},
        {"name": "c", "column": "C", "type": "varchar(10)", "6)": None},  # balanced type: not a split
    ]}]}}
    findings = repair_split_types(raw)
    attrs = raw["ontology"]["entities"][0]["attributes"]
    assert attrs[0] == {"name": "a", "column": "A", "type": "decimal(18,6)"}
    assert attrs[2] == {"name": "c", "column": "C", "type": "varchar(10)", "6)": None}  # left for validation to reject
    assert [f.subject for f in findings] == ["E.A"]
