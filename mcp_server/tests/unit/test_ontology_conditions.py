"""Condition parser: the three notations used by the ontology (OI-09, OI-10, OI-11)."""
from __future__ import annotations

import pytest

from fabric_mcp.ontology.conditions import ColumnEq, ConditionParseError, LiteralEq, parse_column_ref, parse_condition

pytestmark = [pytest.mark.env_local, pytest.mark.gate_pr]

_NAMES = {
    "dbo.fact_claims": "Claim",
    "dbo.dim_product": "Product",
    "dbo.dim_membership": "Membership",
    "dbo.dim_customer": "Customer",
    "fact_claims": "Claim",
    "Claim": "Claim",
    "Product": "Product",
    "AgreementItem": "AgreementItem",
}
resolve = _NAMES.get


def test_relationship_notation() -> None:
    c = parse_condition("dbo.fact_claims.CLAIM_PROD_NUM = dbo.dim_product.PROD_NUM", resolve)
    (j,) = c.predicates
    assert isinstance(j, ColumnEq)
    assert (j.left.entity, j.left.column, j.right.entity, j.right.column) == ("Claim", "CLAIM_PROD_NUM", "Product", "PROD_NUM")
    assert c.annotation is None


def test_multi_column_and() -> None:
    c = parse_condition("dbo.fact_claims.A_COL = dbo.dim_product.B_COL AND dbo.fact_claims.C_COL = dbo.dim_product.D_COL", resolve)
    assert len(c.joins) == 2


def test_entity_notation_with_literal_filter() -> None:
    c = parse_condition("AgreementItem.CONDITION_TYPE = 'ZBGP'", resolve)
    (f,) = c.predicates
    assert isinstance(f, LiteralEq) and f.column.entity == "AgreementItem" and f.value == "ZBGP"
    assert c.joins == ()


def test_trailing_prose_becomes_annotation() -> None:
    c = parse_condition("dbo.dim_membership.TRADE_ORG = dbo.dim_customer.CUSTOMER_NUM for trade-organization enrichment", resolve)
    assert c.annotation == "for trade-organization enrichment"
    assert c.joins[0].right.column == "CUSTOMER_NUM"


def test_unqualified_column_needs_implied_entity() -> None:
    c = parse_condition("CONDITION_TYPE = 'ZBPR'", resolve, default_entity="AgreementItem")
    assert c.filters[0].column.entity == "AgreementItem"
    with pytest.raises(ConditionParseError):
        parse_condition("CONDITION_TYPE = 'ZBPR'", resolve)


def test_unknown_qualifier_is_kept_unresolved() -> None:
    c = parse_condition("dbo.dim_nope.X_COL = dbo.dim_product.PROD_NUM", resolve)
    assert c.joins[0].left.entity is None and c.joins[0].left.qualifier == "dbo.dim_nope"


@pytest.mark.parametrize(
    "text",
    [
        "dbo.fact_claims.CLAIM_PRICING_DT >= dbo.dim_product.PROD_REC_CREATION_DT",  # not equality
        "dbo.fact_claims.A = dbo.dim_product.B some prose AND dbo.fact_claims.C = dbo.dim_product.D",  # prose mid-way
        "MAX(dbo.fact_claims.CLAIM_PRICING_DT) = dbo.dim_product.X",
        "",
    ],
)
def test_rejects_anything_but_documented_equality(text: str) -> None:
    with pytest.raises(ConditionParseError):
        parse_condition(text, resolve)


def test_column_ref() -> None:
    ref = parse_column_ref("dbo.dim_membership.TRADE_ORG", resolve)
    assert (ref.entity, ref.column) == ("Membership", "TRADE_ORG")
    with pytest.raises(ConditionParseError):
        parse_column_ref("TRADE_ORG", resolve)
