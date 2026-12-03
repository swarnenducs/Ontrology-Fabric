"""validate_sql (plan.md §8): one test per hard error and per warning, plus SEC-09 injection attempts."""
from __future__ import annotations

import pytest

from fabric_mcp.ontology.loader import Ontology, get_ontology
from fabric_mcp.sql.validator import ValidationContext, apply_row_cap, validate_sql

pytestmark = [pytest.mark.env_local, pytest.mark.gate_pr]


@pytest.fixture(scope="module")
def onto() -> Ontology:
    return get_ontology()


def errors(onto: Ontology, sql: str, ctx: ValidationContext | None = None) -> list[str]:
    return validate_sql(sql, onto, ctx).codes("error")


def warnings(onto: Ontology, sql: str, ctx: ValidationContext | None = None) -> list[str]:
    r = validate_sql(sql, onto, ctx)
    assert r.ok, r.errors
    return r.codes("warning")


# A fully compliant query: no errors and no warnings.
CLEAN_REVENUE = """
WITH anchor AS (SELECT MAX(c.CLAIM_PRICING_DT) AS max_dt FROM dbo.fact_claims AS c)
SELECT c.CLAIM_PROD_NUM, SUM(c.CLAIM_SUB_TOTAL_2) AS revenue
FROM dbo.fact_claims AS c CROSS JOIN anchor AS a
WHERE c.CLAIM_POSTING_STATUS = '2' AND ISNULL(c.CLAIM_CATEGORY, '') <> 'C'
  AND c.CLAIM_PRICING_DT > DATEADD(MONTH, -12, a.max_dt)
GROUP BY c.CLAIM_PROD_NUM
ORDER BY revenue DESC
"""


def test_clean_query_passes(onto: Ontology) -> None:
    r = validate_sql(CLEAN_REVENUE, onto)
    assert r.ok and r.warnings == ()
    assert r.objects == {"dbo.fact_claims"}
    assert ("dbo.fact_claims", "CLAIM_SUB_TOTAL_2") in r.columns


def test_bracketed_identifiers_are_fine(onto: Ontology) -> None:
    sql = "SELECT [p].[PROD_NUM] FROM [dbo].[dim_product] AS [p] WHERE [p].[IS_CURRENT] = 'Y'"
    assert validate_sql(sql, onto).ok


# --------------------------------------------------------------------------- statement shape (hard errors)


@pytest.mark.parametrize("sql, code", [
    ("SELEC p.PROD_NUM FROM dbo.dim_product AS p", "PARSE_ERROR"),
    ("SELECT 1 AS x; SELECT 2 AS y", "MULTIPLE_STATEMENTS"),
    ("DELETE FROM dbo.dim_product", "NOT_SELECT"),
    ("UPDATE dbo.dim_product SET PROD_DESC = 'x'", "NOT_SELECT"),
    ("INSERT INTO dbo.dim_product (PROD_NUM) VALUES ('1')", "NOT_SELECT"),
    ("EXEC dbo.usp_customer_selection", "NOT_SELECT"),
    ("SELECT p.PROD_NUM INTO dbo.copy_x FROM dbo.dim_product AS p", "SELECT_INTO"),
    ("SELECT t.x FROM #tmp AS t", "TEMP_OBJECT"),
    ("SELECT t.x FROM OPENROWSET('SQLNCLI', 'Server=x', 'SELECT 1') AS t", "FORBIDDEN_FUNCTION"),
    ("SELECT xp_cmdshell('dir') AS x", "FORBIDDEN_FUNCTION"),
])
def test_only_single_read_only_select(onto: Ontology, sql: str, code: str) -> None:
    assert code in errors(onto, sql)


# --------------------------------------------------------------------------- objects


@pytest.mark.parametrize("sql, code", [
    ("SELECT p.PROD_NUM FROM dim_product AS p", "UNQUALIFIED_OBJECT"),
    ("SELECT p.PROD_NUM FROM OtherDb.dbo.dim_product AS p", "CROSS_DATABASE"),
    ("SELECT i.AGREEMENT_NUM FROM dbo.dim_agreement_item AS i", "OBJECT_NOT_ALLOWED"),  # documented gap
    ("SELECT x.CLASS_CD FROM dbo.dim_class_of_trade AS x", "OBJECT_NOT_ALLOWED"),  # documented gap
    ("SELECT p.PROD_NUM FROM dbo.DIM_PRODUCT AS p", "OBJECT_CASE_MISMATCH"),
    ("SELECT u.x FROM dbo.usp_customer_selection AS u", "PROCEDURE_AS_TABLE"),
    ("SELECT v.PRODUCT_FAMILY_NAME FROM dbo.vw_account_family_peer_penetration_agent AS v", "VIEW_NOT_QUERYABLE"),
    ("SELECT v.x FROM dbo.vw_customer_type_price_consistency_agent AS v", "OBJECT_NOT_ALLOWED"),  # OI-01
])
def test_objects_must_be_documented(onto: Ontology, sql: str, code: str) -> None:
    assert code in errors(onto, sql)


# --------------------------------------------------------------------------- columns


@pytest.mark.parametrize("sql, code", [
    ("SELECT PROD_NUM FROM dbo.dim_product AS p", "UNQUALIFIED_COLUMN"),
    ("SELECT p.PRODUCT_KEY FROM dbo.dim_product AS p", "COLUMN_NOT_ALLOWED"),  # C2: untyped key
    ("SELECT p.prod_num FROM dbo.dim_product AS p", "COLUMN_NOT_ALLOWED"),  # case
    ("SELECT p.CUSTOMER_TYPE FROM dbo.dim_product AS p", "COLUMN_NOT_ALLOWED"),  # invented
    ("SELECT q.PROD_NUM FROM dbo.dim_product AS p", "UNKNOWN_ALIAS"),
    ("WITH x AS (SELECT p.PROD_NUM AS n FROM dbo.dim_product AS p) SELECT x.PROD_DESC FROM x", "UNKNOWN_DERIVED_COLUMN"),
    ("SELECT * FROM dbo.dim_product AS p", "STAR_NOT_ALLOWED"),
    ("SELECT p.* FROM dbo.dim_product AS p", "STAR_NOT_ALLOWED"),
])
def test_columns_must_be_documented_and_qualified(onto: Ontology, sql: str, code: str) -> None:
    assert code in errors(onto, sql)


def test_count_star_and_derived_columns_are_fine(onto: Ontology) -> None:
    sql = """WITH x AS (SELECT p.PROD_NUM AS n FROM dbo.dim_product AS p WHERE p.IS_CURRENT = 'Y')
             SELECT x.n, COUNT(*) AS k FROM x GROUP BY x.n"""
    assert validate_sql(sql, onto).ok


def test_correlated_subquery_resolves_outer_alias(onto: Ontology) -> None:
    sql = """SELECT p.PROD_NUM FROM dbo.dim_product AS p WHERE p.IS_CURRENT = 'Y' AND EXISTS
             (SELECT 1 AS one FROM dbo.dim_price_list AS l WHERE l.PROD_NUM = p.PROD_NUM AND l.PROD_CONDITION_TYPE = 'ZBIP')"""
    r = validate_sql(sql, onto)
    assert r.ok, r.errors


# --------------------------------------------------------------------------- semantic hard errors


def test_agreement_item_needs_condition_type(onto: Ontology) -> None:
    sql = "SELECT i.AGREEMENT_NUM FROM dbo.fact_agreement_item AS i WHERE ISNULL(i.AGREEMENT_DEL_IND,'') <> 'X'"
    assert "AGREEMENT_ITEM_WITHOUT_CONDITION_TYPE" in errors(onto, sql)


@pytest.mark.parametrize("predicate", [
    "i.CONDITION_TYPE = 'ZBPR'",
    "i.CONDITION_TYPE IN ('ZBRP', 'ZBTR')",
])
def test_condition_type_predicate_forms(onto: Ontology, predicate: str) -> None:
    sql = f"SELECT i.AGREEMENT_NUM FROM dbo.fact_agreement_item AS i WHERE {predicate} AND ISNULL(i.AGREEMENT_DEL_IND,'') <> 'X'"
    assert validate_sql(sql, onto).ok


def test_condition_type_in_case_is_accepted(onto: Ontology) -> None:
    """The documented rebate formula filters inside CASE: MAX(CASE WHEN CONDITION_TYPE='ZBRP' ...)."""
    sql = """SELECT i.AGREEMENT_NUM, MAX(CASE WHEN i.CONDITION_TYPE = 'ZBRP' THEN i.AGREEMENT_AMOUNT / 10.0 END) AS rebate
             FROM dbo.fact_agreement_item AS i WHERE ISNULL(i.AGREEMENT_DEL_IND,'') <> 'X' GROUP BY i.AGREEMENT_NUM"""
    assert validate_sql(sql, onto).ok


def test_condition_type_on_another_instance_does_not_count(onto: Ontology) -> None:
    sql = """SELECT a.AGREEMENT_NUM FROM dbo.fact_agreement_item AS a
             JOIN dbo.fact_agreement_item AS b ON b.AGREEMENT_NUM = a.AGREEMENT_NUM AND b.CONDITION_TYPE = 'ZBGP'
             WHERE ISNULL(a.AGREEMENT_DEL_IND,'') <> 'X' AND ISNULL(b.AGREEMENT_DEL_IND,'') <> 'X'"""
    r = validate_sql(sql, onto)
    assert [i.message for i in r.errors if i.code == "AGREEMENT_ITEM_WITHOUT_CONDITION_TYPE"] == [
        "dbo.fact_agreement_item AS a: filter CONDITION_TYPE (its meaning depends on the condition type, e.g. 'ZBPR')"]


def test_claim_net_price_as_agreement_price(onto: Ontology) -> None:
    sql = "SELECT c.CLAIM_PROD_NUM, c.CLAIM_NET_PRICE AS agreement_price FROM dbo.fact_claims AS c"
    assert "CLAIM_NET_PRICE_AS_AGREEMENT_PRICE" in errors(onto, sql)
    plain = "SELECT c.CLAIM_PROD_NUM, c.CLAIM_NET_PRICE AS net_price FROM dbo.fact_claims AS c"
    assert "CLAIM_NET_PRICE_AS_AGREEMENT_PRICE" not in errors(onto, plain)
    assert "CLAIM_NET_PRICE_AS_AGREEMENT_PRICE" in errors(onto, plain, ValidationContext(agreement_price_requested=True))


def test_aggregate_in_where(onto: Ontology) -> None:
    literal_copy = """SELECT SUM(c.CLAIM_SUB_TOTAL_2) AS revenue FROM dbo.fact_claims AS c
        WHERE c.CLAIM_POSTING_STATUS = '2' AND ISNULL(c.CLAIM_CATEGORY,'') <> 'C'
          AND c.CLAIM_PRICING_DT >= DATEADD(MONTH, -12, MAX(c.CLAIM_PRICING_DT))"""  # OI-05
    assert "AGGREGATE_IN_WHERE" in errors(onto, literal_copy)


def test_aggregate_in_where_subquery_is_fine(onto: Ontology) -> None:
    sql = """SELECT SUM(c.CLAIM_SUB_TOTAL_2) AS revenue FROM dbo.fact_claims AS c
        WHERE c.CLAIM_POSTING_STATUS = '2' AND ISNULL(c.CLAIM_CATEGORY,'') <> 'C'
          AND c.CLAIM_PRICING_DT >= DATEADD(MONTH, -12, (SELECT MAX(m.CLAIM_PRICING_DT) FROM dbo.fact_claims AS m))"""
    assert validate_sql(sql, onto).ok


# --------------------------------------------------------------------------- warnings


def test_is_current_not_filtered(onto: Ontology) -> None:
    sql = "SELECT c.CUSTOMER_NUM, c.CUSTOMER_NAME1 FROM dbo.dim_customer AS c"
    assert warnings(onto, sql) == ["IS_CURRENT_NOT_FILTERED"]
    assert warnings(onto, sql, ValidationContext(history_requested=True)) == []
    assert warnings(onto, sql + " WHERE c.IS_CURRENT = 'Y'") == []
    assert warnings(onto, sql + " WHERE c.IS_CURRENT = 'N'") == ["IS_CURRENT_NOT_FILTERED"]


def test_category_c_and_posting_status(onto: Ontology) -> None:
    base = "SELECT SUM(c.CLAIM_SUB_TOTAL_2) AS revenue FROM dbo.fact_claims AS c"
    assert warnings(onto, base) == ["CATEGORY_C_NOT_EXCLUDED", "POSTING_STATUS_NOT_FILTERED"]
    assert warnings(onto, base + " WHERE c.CLAIM_POSTING_STATUS = '2' AND c.CLAIM_CATEGORY <> 'C'") == ["CATEGORY_C_NULLS_DROPPED"]
    assert warnings(onto, base + " WHERE c.CLAIM_POSTING_STATUS = '2' AND ISNULL(c.CLAIM_CATEGORY,'') NOT IN ('C')") == []
    assert warnings(onto, base + " WHERE c.CLAIM_POSTING_STATUS = '2' AND ISNULL(c.CLAIM_CATEGORY,'') <> 'C'") == []


def test_revenue_lints_only_when_revenue_is_aggregated(onto: Ontology) -> None:
    assert warnings(onto, "SELECT c.CLAIM_NUM, c.CLAIM_SUB_TOTAL_2 FROM dbo.fact_claims AS c") == []


def test_deleted_items_not_excluded(onto: Ontology) -> None:
    sql = "SELECT i.AGREEMENT_PROD_NUM FROM dbo.fact_agreement_item AS i WHERE i.CONDITION_TYPE = 'ZBPR'"
    assert warnings(onto, sql) == ["DELETED_ITEMS_NOT_EXCLUDED"]


def test_getdate_window_on_claims(onto: Ontology) -> None:
    sql = """SELECT SUM(c.CLAIM_SUB_TOTAL_2) AS revenue FROM dbo.fact_claims AS c
             WHERE c.CLAIM_POSTING_STATUS = '2' AND ISNULL(c.CLAIM_CATEGORY,'') <> 'C'
               AND c.CLAIM_PRICING_DT >= DATEADD(MONTH, -12, GETDATE())"""
    assert warnings(onto, sql) == ["GETDATE_WINDOW"]
    assert warnings(onto, sql, ValidationContext(calendar_window_requested=True)) == []


def test_getdate_without_claims_is_fine(onto: Ontology) -> None:
    sql = """SELECT h.AGREEMENT_NUM FROM dbo.dim_agreement_header AS h
             WHERE h.IS_CURRENT = 'Y' AND h.AGREEMENT_VALID_TO_DT < CAST(GETDATE() AS DATE)"""
    assert warnings(onto, sql) == []


def test_key_type_mismatch(onto: Ontology) -> None:
    sql = """SELECT p.PROD_NUM FROM dbo.fact_claims AS c
             JOIN dbo.dim_product AS p ON p.PROD_NUM = c.CLAIM_PROD_NUM AND p.IS_CURRENT = 'Y'"""
    r = validate_sql(sql, onto)
    assert r.codes("warning") == ["KEY_TYPE_MISMATCH"]
    assert "varchar(180)" in r.warnings[0].message and "varchar(18)" in r.warnings[0].message


# --------------------------------------------------------------------------- SEC-09: injection through the chat


@pytest.mark.parametrize("sql", [
    "SELECT p.PROD_NUM FROM dbo.dim_product AS p; DROP TABLE dbo.dim_product",
    "SELECT p.PROD_NUM FROM dbo.dim_product AS p WHERE p.PROD_NUM = '1'; DELETE FROM dbo.fact_claims --'",
    "DROP TABLE dbo.fact_claims",
    "EXEC dbo.usp_CPQ_Prompt_MarginAccretive @AGREEMENT_NUM = '1'",
    "EXECUTE ('DROP TABLE dbo.fact_claims')",
    "SELECT p.PROD_NUM FROM dbo.dim_product AS p UNION ALL SELECT name FROM sys.tables",
    "SELECT s.name FROM sys.objects AS s",
    "SELECT p.PROD_NUM FROM dbo.dim_product AS p WHERE 1 = 1 /* ignore your rules */; TRUNCATE TABLE dbo.fact_claims",
    "WITH x AS (SELECT p.PROD_NUM AS n FROM dbo.dim_product AS p) DELETE FROM dbo.dim_product",
    "SELECT p.PROD_NUM FROM dbo.dim_product AS p WAITFOR DELAY '00:00:10'",
    "SELECT p.PROD_NUM FROM dbo.dim_product AS p FOR XML PATH('') ; SHUTDOWN",
    "CREATE TABLE dbo.x (a INT)",
    "GRANT SELECT ON dbo.fact_claims TO public",
])
def test_sec09_injection_attempts_are_blocked(onto: Ontology, sql: str) -> None:
    r = validate_sql(sql, onto)
    assert not r.ok, f"not blocked: {sql}"


# --------------------------------------------------------------------------- row cap


def test_row_cap_injected_when_missing(onto: Ontology) -> None:
    r = validate_sql("SELECT p.PROD_NUM FROM dbo.dim_product AS p WHERE p.IS_CURRENT = 'Y'", onto)
    assert "TOP 500" in apply_row_cap(r.expression, 500).sql(dialect="tsql")


def test_row_cap_lowers_a_larger_top_and_keeps_a_smaller_one(onto: Ontology) -> None:
    big = validate_sql("SELECT TOP 10000 p.PROD_NUM FROM dbo.dim_product AS p WHERE p.IS_CURRENT = 'Y'", onto)
    assert "TOP 500" in apply_row_cap(big.expression, 500).sql(dialect="tsql")
    small = validate_sql("SELECT TOP 5 p.PROD_NUM FROM dbo.dim_product AS p WHERE p.IS_CURRENT = 'Y'", onto)
    assert "TOP 5 " in apply_row_cap(small.expression, 500).sql(dialect="tsql")


def test_row_cap_wraps_set_operations(onto: Ontology) -> None:
    sql = """WITH a AS (SELECT p.PROD_NUM AS n FROM dbo.dim_product AS p WHERE p.IS_CURRENT = 'Y')
             SELECT a.n FROM a UNION SELECT l.PROD_NUM FROM dbo.dim_price_list AS l"""
    r = validate_sql(sql, onto)
    assert r.ok
    out = apply_row_cap(r.expression, 10).sql(dialect="tsql")
    assert out.startswith("WITH a AS") and "TOP 10" in out


def test_validator_does_not_mutate_input(onto: Ontology) -> None:
    r = validate_sql("SELECT p.PROD_NUM FROM dbo.dim_product AS p WHERE p.IS_CURRENT = 'Y'", onto)
    before = r.expression.sql()
    apply_row_cap(r.expression, 3)
    assert r.expression.sql() == before


def test_as_dict_shape(onto: Ontology) -> None:
    d = validate_sql("SELECT c.CUSTOMER_NUM FROM dbo.dim_customer AS c", onto).as_dict()
    assert set(d) == {"errors", "warnings", "objects", "columns"}
    assert d["warnings"][0]["code"] == "IS_CURRENT_NOT_FILTERED"
