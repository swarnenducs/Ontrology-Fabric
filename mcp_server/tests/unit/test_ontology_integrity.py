"""Integrity checks (plan.md §4.2): each check is proven to fire by injecting a fault into a copy of the
real ontology, and the waiver mechanics (no blanket pass, stale detection) are pinned down."""
from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from fabric_mcp.ontology.integrity import Finding, apply_waivers
from fabric_mcp.ontology.loader import Ontology, load_ontology
from fabric_mcp.ontology.models import WaiverFile
from tests.support.ontology_files import entity, metric, raw_ontology, relationship, write_files

pytestmark = [pytest.mark.env_local, pytest.mark.gate_pr]


def _report(tmp_path: Path, raw=None, **kw) -> Ontology:
    files = write_files(tmp_path, raw, **kw)
    return load_ontology(files.ontology, files.overlays, files.waivers, enforce=False)


def _unwaived(onto: Ontology) -> set[tuple[str, str, str]]:
    return {(f.check, f.code, f.subject) for f in onto.integrity.unwaived}


def test_baseline_copy_is_clean(tmp_path: Path) -> None:
    onto = _report(tmp_path, raw_ontology())  # the raw copy keeps the split types, so OI-18 still applies
    assert _unwaived(onto) == set()
    assert onto.integrity.stale_waivers == ()


def test_quoting_the_types_makes_the_split_type_waiver_stale(tmp_path: Path) -> None:
    from fabric_mcp.ontology.loader import repair_split_types

    raw = raw_ontology()
    repair_split_types(raw)  # as if the ontology quoted its types upstream
    onto = _report(tmp_path, raw)
    assert _unwaived(onto) == set()
    assert {s.waiver_id for s in onto.integrity.stale_waivers} == {"OI-18"}  # the signal to delete OI-18


# --------------------------------------------------------------------------- check 1: join columns


def test_unknown_join_column(tmp_path: Path) -> None:
    raw = raw_ontology()
    relationship(raw, "claim_references_agreement")["join_condition"] = (
        "dbo.fact_claims.CLAIM_FINALISED_AGREEMENT_X = dbo.dim_agreement_header.AGREEMENT_NUM")
    assert ("join_columns", "unknown_column", "Claim.CLAIM_FINALISED_AGREEMENT_X") in _unwaived(_report(tmp_path, raw))


def test_unknown_table_in_join(tmp_path: Path) -> None:
    raw = raw_ontology()
    relationship(raw, "product_has_price_list")["join_condition"] = "dbo.dim_product.PROD_NUM = dbo.dim_agreement_item.PROD_NUM"
    found = _unwaived(_report(tmp_path, raw))
    assert ("join_columns", "unknown_entity", "dbo.dim_agreement_item") in found


def test_join_must_connect_its_declared_entities(tmp_path: Path) -> None:
    raw = raw_ontology()
    relationship(raw, "product_has_price_list")["join_condition"] = "dbo.dim_product.PROD_NUM = dbo.dim_product_cost_cogs.PROD_NUM"
    assert any(c == "join_entity_mismatch" for _, c, _ in _unwaived(_report(tmp_path, raw)))


def test_unknown_column_in_canonical_path_filter(tmp_path: Path) -> None:
    raw = raw_ontology()
    path = next(p for p in raw["ontology"]["canonical_join_paths"] if p["name"] == "customer_product_sales")
    path["filters"].append("Product.IS_ACTIVE = 'Y'")
    assert ("join_columns", "unknown_column", "Product.IS_ACTIVE") in _unwaived(_report(tmp_path, raw))


def test_unparseable_condition(tmp_path: Path) -> None:
    raw = raw_ontology()
    relationship(raw, "product_has_cost_history")["join_condition"] = "dbo.dim_product.PROD_NUM LIKE dbo.dim_product_cost_cogs.PROD_NUM"
    assert any(c == "unparseable_condition" for _, c, _ in _unwaived(_report(tmp_path, raw)))


def test_condition_type_column_checked(tmp_path: Path) -> None:
    raw = raw_ontology()
    raw["ontology"]["condition_types"][0]["price_column"] = "AGREEMENT_PRICE"
    assert ("join_columns", "unknown_column", "AgreementItem.AGREEMENT_PRICE") in _unwaived(_report(tmp_path, raw))


def test_default_filter_column_checked(tmp_path: Path) -> None:
    raw = raw_ontology()
    entity(raw, "Customer")["default_filter"] = "IS_ACTIVE = 'Y'"
    assert ("join_columns", "unknown_column", "Customer.IS_ACTIVE") in _unwaived(_report(tmp_path, raw))


# --------------------------------------------------------------------------- check 2: object references


def test_undocumented_view_in_metric(tmp_path: Path) -> None:
    raw = raw_ontology()
    metric(raw, "account_family_share")["preferred_view"] = "dbo.vw_invented_view"
    assert ("object_references", "undocumented_object", "dbo.vw_invented_view") in _unwaived(_report(tmp_path, raw))


def test_undocumented_procedure_and_wrong_kind(tmp_path: Path) -> None:
    raw = raw_ontology()
    metric(raw, "target_price")["source_procedure"] = "dbo.usp_invented"
    metric(raw, "walkaway_price")["source_procedure"] = "dbo.vw_price_list"  # a view, not a procedure
    found = _unwaived(_report(tmp_path, raw))
    assert ("object_references", "undocumented_object", "dbo.usp_invented") in found
    assert ("object_references", "wrong_object_kind", "dbo.vw_price_list") in found


def test_case_mismatch_is_not_accepted(tmp_path: Path) -> None:
    raw = raw_ontology()
    metric(raw, "discount_percent_vs_list")["preferred_view"] = "dbo.VW_DISCOUNT_BEHAVIOUR_AGENT"
    assert ("object_references", "object_case_mismatch", "dbo.VW_DISCOUNT_BEHAVIOUR_AGENT") in _unwaived(_report(tmp_path, raw))


def test_objects_named_in_rule_text(tmp_path: Path) -> None:
    raw = raw_ontology()
    raw["ontology"]["semantic_rules"].append({"id": "X", "rule": "Use dbo.vw_secret_view or fact_hidden for this."})
    found = _unwaived(_report(tmp_path, raw))
    assert ("object_references", "undocumented_object", "dbo.vw_secret_view") in found
    assert ("object_references", "undocumented_object", "fact_hidden") in found


# --------------------------------------------------------------------------- check 3: referenced columns


def test_unknown_column_in_metric_formula(tmp_path: Path) -> None:
    raw = raw_ontology()
    metric(raw, "realized_asp_per_ea")["formula"] = "SUM(CLAIM_SUB_TOTAL_2) / NULLIF(SUM(CLAIM_EA_QTY),0)"
    assert ("referenced_columns", "unknown_column", "realized_asp_per_ea.CLAIM_EA_QTY") in _unwaived(_report(tmp_path, raw))


def test_qualified_metric_column_must_be_on_that_table(tmp_path: Path) -> None:
    raw = raw_ontology()
    metric(raw, "list_price_per_ea")["formula"] = "dbo.dim_price_list.CLAIM_SUB_TOTAL_2"  # real column, wrong table
    assert ("referenced_columns", "unknown_column", "PriceList.CLAIM_SUB_TOTAL_2") in _unwaived(_report(tmp_path, raw))


def test_string_literals_and_labels_are_not_columns(tmp_path: Path) -> None:
    raw = raw_ontology()
    metric(raw, "agreement_product_price_per_ea")["filter"] = "CONDITION_TYPE = 'NOT_A_COLUMN'"
    assert _unwaived(_report(tmp_path, raw)) == set()


def test_example_columns_on_entity(tmp_path: Path) -> None:
    raw = raw_ontology()
    raw["ontology"]["natural_language_examples"][0]["mapping"]["fields"].append("AGREEMENT_PRICE_EA")
    assert ("referenced_columns", "unknown_column", "example[0].AGREEMENT_PRICE_EA") in _unwaived(_report(tmp_path, raw))


def test_rule_column_references(tmp_path: Path) -> None:
    raw = raw_ontology()
    raw["ontology"]["semantic_rules"].append({"id": "X", "rule": "Map COT to dim_membership.MEM_COT."})
    assert ("referenced_columns", "unknown_column", "Membership.MEM_COT") in _unwaived(_report(tmp_path, raw))


# --------------------------------------------------------------------------- check 4: collisions


def test_case_only_object_collision(tmp_path: Path) -> None:
    raw = raw_ontology()
    raw["ontology"]["curated_views"]["product_price_cost"].append({"view": "dbo.VW_PRICE_LIST", "purpose": "dup"})
    found = _unwaived(_report(tmp_path, raw))
    assert ("name_collisions", "case_collision", "dbo.VW_PRICE_LIST | dbo.vw_price_list") in found


def test_case_only_column_collision(tmp_path: Path) -> None:
    raw = raw_ontology()
    entity(raw, "Customer")["attributes"].append({"name": "city_2", "column": "Customer_City", "type": "varchar(100)"})
    assert any(c == "case_collision" and s.startswith("Customer:") for _, c, s in _unwaived(_report(tmp_path, raw)))


# --------------------------------------------------------------------------- structure


def test_duplicate_names(tmp_path: Path) -> None:
    raw = raw_ontology()
    raw["ontology"]["metrics"].append(dict(metric(raw, "gross_profit")))
    assert ("structure", "duplicate_name", "metric:gross_profit") in _unwaived(_report(tmp_path, raw))


def test_new_key_type_mismatch_is_not_covered_by_existing_waivers(tmp_path: Path) -> None:
    raw = raw_ontology()
    for a in entity(raw, "Customer")["attributes"]:
        if a["column"] == "CUSTOMER_NUM":
            a["type"] = "bigint"
    found = _unwaived(_report(tmp_path, raw))
    assert ("structure", "key_type_mismatch", "Claim.CLAIM_BILL_TO_CUSTOMER = Customer.CUSTOMER_NUM") in found


def test_aggregate_in_row_filter(tmp_path: Path) -> None:
    raw = raw_ontology()
    metric(raw, "actual_ea_quantity")["filters"].append("CLAIM_PRICING_DT = MAX(CLAIM_PRICING_DT)")
    assert ("structure", "aggregate_in_row_filter", "actual_ea_quantity") in _unwaived(_report(tmp_path, raw))


def test_new_untyped_key(tmp_path: Path) -> None:
    raw = raw_ontology()
    entity(raw, "Agreement")["primary_key"] = "AGREEMENT_SK"
    assert ("structure", "untyped_key_column", "Agreement.AGREEMENT_SK") in _unwaived(_report(tmp_path, raw))


# --------------------------------------------------------------------------- overlays


def test_overlay_for_undocumented_view_is_a_finding_and_not_allowlisted(tmp_path: Path) -> None:
    overlay = {"views": {"dbo.vw_invented": {"evidence": "Sheet!A1:B2", "columns": [{"name": "X_COL", "type": "int"}]}}}
    onto = _report(tmp_path, overlays={"view_columns.yml": overlay})
    assert ("overlay_coverage", "overlay_unknown_object", "dbo.vw_invented") in _unwaived(onto)
    assert "dbo.vw_invented" not in onto.column_allowlist


def test_overlay_makes_a_documented_view_queryable(tmp_path: Path) -> None:
    view = "dbo.vw_account_family_peer_penetration_agent"
    cols = ["CUSTOMER_NUM", "PRODUCT_FAMILY_NAME", "ACCOUNT_FAMILY_SHARE_PCT", "PEER_AVG_SHARE_PCT",
            "SHARE_GAP_VS_PEERS", "PENETRATION_FLAG", "OPPORTUNITY_REVENUE_USD"]
    overlay = {"views": {view: {"evidence": "Views!A1:G9", "columns": [{"name": c, "type": "varchar(10)"} for c in cols]}}}
    onto = _report(tmp_path, overlays={"view_columns.yml": overlay})
    assert view in onto.queryable_views
    assert onto.column_allowlist[view] == frozenset(cols)
    assert not any(f.subject == view for f, _ in onto.integrity.waived if f.code == "view_columns_missing")
    # The OI-02 pattern for this view's example columns now matches nothing: reported as stale.
    assert any(s.waiver_id == "OI-02" and s.subject.startswith(view) for s in onto.integrity.stale_waivers)


def test_mirror_must_cover_every_entity_table(tmp_path: Path) -> None:
    mirror = {"schema": "dbo", "tables": ["dbo.dim_customer"], "views": []}
    found = _unwaived(_report(tmp_path, overlays={"local_mirror.yml": mirror}))
    assert ("overlay_coverage", "mirror_missing_table", "dbo.fact_claims") in found


def test_mirror_cannot_add_undocumented_objects(tmp_path: Path) -> None:
    mirror = {"schema": "dbo", "tables": [*_all_tables(), "dbo.dim_agreement_item"], "views": ["dbo.vw_price_list"]}
    found = _unwaived(_report(tmp_path, overlays={"local_mirror.yml": mirror}))
    assert ("overlay_coverage", "mirror_unknown_object", "dbo.dim_agreement_item") in found
    assert ("overlay_coverage", "mirror_view_without_columns", "dbo.vw_price_list") in found


def _all_tables() -> list[str]:
    return [e["table_name"] for e in raw_ontology()["ontology"]["entities"]]


# --------------------------------------------------------------------------- waiver mechanics


def _f(code: str, subject: str) -> Finding:
    return Finding("structure", code, subject, "where", "msg")


def _waivers(*matches: dict) -> list:
    return WaiverFile.model_validate({"waivers": [{
        "id": "W", "title": "t", "description": "d", "impact": "i", "handling": "h", "matches": list(matches)}]}).waivers


def test_waiver_matches_check_code_and_subject() -> None:
    w = _waivers({"check": "structure", "code": "untyped_key_column", "subject": "Customer.*"})
    report = apply_waivers([_f("untyped_key_column", "Customer.CUSTOMER_KEY"), _f("untyped_key_column", "Product.PRODUCT_KEY"),
                            _f("scd_without_default_filter", "Customer.X")], w)
    assert [f.subject for f in report.unwaived] == ["Product.PRODUCT_KEY", "Customer.X"]
    assert not report.ok


def test_stale_waiver_fails_the_report() -> None:
    report = apply_waivers([], _waivers({"check": "structure", "code": "untyped_key_column", "subject": "Gone.KEY"}))
    assert report.stale_waivers and not report.ok


def test_waivers_cannot_name_non_ontology_checks() -> None:
    with pytest.raises(ValidationError):  # e.g. a security test id can never be waived here (validation §E.2)
        _waivers({"check": "jwt_validation", "code": "JWT-01", "subject": "*"})


def test_waiver_ids_are_unique() -> None:
    entry = {"id": "W", "title": "t", "description": "d", "impact": "i", "handling": "h",
             "matches": [{"check": "structure", "code": "c", "subject": "s"}]}
    with pytest.raises(ValidationError, match="duplicate"):
        WaiverFile.model_validate({"waivers": [entry, entry]})
