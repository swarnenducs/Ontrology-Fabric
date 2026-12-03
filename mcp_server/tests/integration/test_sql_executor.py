"""Execution on the local mirror: validation gate, row cap, timeout, read-only, startup check, and the
hand-written reference SQL for golden questions Q1-Q8 (Phase 4 exit criterion)."""
from __future__ import annotations

import sqlite3
from datetime import date
from pathlib import Path

import pytest
from sqlalchemy import exc as sa_exc

from scripts.seed_gold_mirror import GOLDEN_AGREEMENT, next_quarter
from fabric_mcp.config import Settings
from fabric_mcp.ontology.loader import Ontology
from fabric_mcp.sql.dialect import LocalUnsupportedError
from fabric_mcp.sql.engine import GoldNotReadyError, check_gold_ready, gold_engine, local_engine
from fabric_mcp.sql.executor import QueryTimeoutError, SqlValidationError, execute_readonly

pytestmark = [pytest.mark.env_local, pytest.mark.gate_pr]

REBATE_AGREEMENT = "0000012347"  # seeded with a deleted ZBRP row (k % 10 == 2)

ANCHOR = "WITH anchor AS (SELECT MAX(c0.CLAIM_PRICING_DT) AS max_dt FROM dbo.fact_claims AS c0)"
POSTED = "c.CLAIM_POSTING_STATUS = '2' AND ISNULL(c.CLAIM_CATEGORY, '') <> 'C'"
WINDOW = "c.CLAIM_PRICING_DT > DATEADD(MONTH, -12, a.max_dt) AND c.CLAIM_PRICING_DT <= a.max_dt"

GOLDEN = {
    "Q1": f"""SELECT i.AGREEMENT_NUM, i.AGREEMENT_PROD_NUM, i.AGREEMENT_DERIVED_EA_AMOUNT
        FROM dbo.fact_agreement_item AS i
        WHERE i.CONDITION_TYPE = 'ZBPR' AND i.AGREEMENT_NUM = '{GOLDEN_AGREEMENT}' AND ISNULL(i.AGREEMENT_DEL_IND, '') <> 'X'
        ORDER BY i.AGREEMENT_PROD_NUM""",
    "Q2": f"""{ANCHOR}
        SELECT c.CLAIM_FINALISED_AGREEMENT, c.CLAIM_PROD_NUM, SUM(c.CLAIM_SUB_TOTAL_2) AS revenue
        FROM dbo.fact_claims AS c CROSS JOIN anchor AS a
        WHERE {POSTED} AND {WINDOW}
        GROUP BY c.CLAIM_FINALISED_AGREEMENT, c.CLAIM_PROD_NUM
        ORDER BY revenue DESC""",
    "Q3": f"""SELECT DISTINCT cu.CUSTOMER_NUM, cu.CUSTOMER_NAME1
        FROM dbo.dim_agreement_header AS h
        JOIN dbo.fact_agreement_item AS i ON i.AGREEMENT_NUM = h.AGREEMENT_NUM AND i.CONDITION_TYPE = 'ZBGP'
            AND ISNULL(i.AGREEMENT_DEL_IND, '') <> 'X'
        JOIN dbo.dim_membership AS m ON m.TRADE_ORG = i.CUSTOMER_NUM AND m.IS_CURRENT = 'Y'
        JOIN dbo.dim_customer AS cu ON cu.CUSTOMER_NUM = m.CUSTOMER_NUM AND cu.IS_CURRENT = 'Y'
        WHERE h.AGREEMENT_NUM = '{GOLDEN_AGREEMENT}' AND h.IS_CURRENT = 'Y'
        ORDER BY cu.CUSTOMER_NUM""",
    "Q4": f"""{ANCHOR},
        latest_cost AS (
            SELECT k.PROD_NUM, k.PROD_VALUATION_AREA, k.PROD_COST_DERIVED_EA,
                   ROW_NUMBER() OVER (PARTITION BY k.PROD_NUM, k.PROD_VALUATION_AREA
                                      ORDER BY k.PROD_FISCAL_PERIOD DESC, k.PROD_CURRENT_PERIOD DESC) AS rn
            FROM dbo.dim_product_cost_cogs AS k)
        SELECT p.PROD_MAJOR_GRP_DESC,
               SUM(c.CLAIM_SUB_TOTAL_2) AS net_sales,
               SUM(c.CLAIM_DERIVED_EA_QTY * lc.PROD_COST_DERIVED_EA) AS product_cost,
               (SUM(c.CLAIM_SUB_TOTAL_2) - SUM(c.CLAIM_DERIVED_EA_QTY * lc.PROD_COST_DERIVED_EA))
                   / NULLIF(SUM(c.CLAIM_SUB_TOTAL_2), 0) * 100 AS gross_margin_pct
        FROM dbo.fact_claims AS c
        CROSS JOIN anchor AS a
        JOIN dbo.dim_product AS p ON p.PROD_NUM = c.CLAIM_PROD_NUM AND p.IS_CURRENT = 'Y'
        JOIN latest_cost AS lc ON lc.PROD_NUM = c.CLAIM_PROD_NUM AND lc.PROD_VALUATION_AREA = c.CLAIM_PLANT_ID AND lc.rn = 1
        WHERE {POSTED} AND {WINDOW}
        GROUP BY p.PROD_MAJOR_GRP_DESC
        ORDER BY p.PROD_MAJOR_GRP_DESC""",
    "Q5": f"""{ANCHOR},
        sales AS (
            SELECT c.CLAIM_BILL_TO_CUSTOMER AS customer_num, c.CLAIM_PROD_NUM AS prod_num,
                   SUM(c.CLAIM_SUB_TOTAL_2) / NULLIF(SUM(c.CLAIM_DERIVED_EA_QTY), 0) AS realized_asp_ea
            FROM dbo.fact_claims AS c CROSS JOIN anchor AS a
            WHERE {POSTED} AND {WINDOW}
            GROUP BY c.CLAIM_BILL_TO_CUSTOMER, c.CLAIM_PROD_NUM)
        SELECT s.customer_num, s.prod_num, l.PROD_DERIVED_EA_LIST_PRICE AS list_price_ea, s.realized_asp_ea,
               (l.PROD_DERIVED_EA_LIST_PRICE - s.realized_asp_ea) / NULLIF(l.PROD_DERIVED_EA_LIST_PRICE, 0) AS discount_pct,
               CASE WHEN (l.PROD_DERIVED_EA_LIST_PRICE - s.realized_asp_ea) / NULLIF(l.PROD_DERIVED_EA_LIST_PRICE, 0) >= 0.40 THEN 'Deep'
                    WHEN (l.PROD_DERIVED_EA_LIST_PRICE - s.realized_asp_ea) / NULLIF(l.PROD_DERIVED_EA_LIST_PRICE, 0) >= 0.25 THEN 'High'
                    WHEN (l.PROD_DERIVED_EA_LIST_PRICE - s.realized_asp_ea) / NULLIF(l.PROD_DERIVED_EA_LIST_PRICE, 0) >= 0.10 THEN 'Moderate'
                    ELSE 'Low' END AS discount_tier
        FROM sales AS s
        JOIN dbo.dim_price_list AS l ON l.PROD_NUM = s.prod_num AND l.PROD_CONDITION_TYPE = 'ZBIP'""",
    "Q6": f"""{ANCHOR},
        own AS (
            SELECT p.PROD_ICC_CODE AS icc, SUM(c.CLAIM_SUB_TOTAL_2) / NULLIF(SUM(c.CLAIM_DERIVED_EA_QTY), 0) AS own_asp
            FROM dbo.fact_claims AS c CROSS JOIN anchor AS a
            JOIN dbo.dim_product AS p ON p.PROD_NUM = c.CLAIM_PROD_NUM AND p.IS_CURRENT = 'Y'
            WHERE {POSTED} AND {WINDOW} AND p.PROD_ICC_CODE IS NOT NULL
            GROUP BY p.PROD_ICC_CODE)
        SELECT o.icc, o.own_asp, SUM(g.REVENUE) / NULLIF(SUM(g.UNITS), 0) AS competitor_asp
        FROM own AS o
        JOIN dbo.gld_clarivate_usdrg_summary AS g ON g.PROD_ID = o.icc
        GROUP BY o.icc, o.own_asp
        ORDER BY o.icc""",
    "Q7": f"""SELECT i.AGREEMENT_NUM,
               MAX(CASE WHEN i.CONDITION_TYPE = 'ZBRP' THEN i.AGREEMENT_AMOUNT / 10.0 END) AS rebate_pct,
               MAX(CASE WHEN i.CONDITION_TYPE = 'ZBTR' THEN i.AGREEMENT_AMOUNT END) AS admin_fee_pct
        FROM dbo.fact_agreement_item AS i
        WHERE i.AGREEMENT_NUM = '{REBATE_AGREEMENT}' AND i.CONDITION_TYPE IN ('ZBRP', 'ZBTR')
          AND ISNULL(i.AGREEMENT_DEL_IND, '') <> 'X'
        GROUP BY i.AGREEMENT_NUM""",
    "Q8": """SELECT h.AGREEMENT_NUM, h.AGREEMENT_DESC, h.AGREEMENT_VALID_TO_DT
        FROM dbo.dim_agreement_header AS h
        WHERE h.IS_CURRENT = 'Y'
          AND h.AGREEMENT_VALID_TO_DT >= DATEADD(QUARTER, 1, DATEFROMPARTS(YEAR(GETDATE()), (DATEPART(QUARTER, GETDATE()) - 1) * 3 + 1, 1))
          AND h.AGREEMENT_VALID_TO_DT < DATEADD(QUARTER, 2, DATEFROMPARTS(YEAR(GETDATE()), (DATEPART(QUARTER, GETDATE()) - 1) * 3 + 1, 1))
        ORDER BY h.AGREEMENT_VALID_TO_DT""",
}

# Warnings each reference query is expected to raise (documented, not defects).
EXPECTED_WARNINGS = {"Q4": {"KEY_TYPE_MISMATCH"}, "Q6": {"KEY_TYPE_MISMATCH"}}


def _run(sql: str, settings: Settings, onto: Ontology):
    return execute_readonly(sql, settings=settings, onto=onto)


@pytest.mark.parametrize("qid", sorted(GOLDEN))
def test_golden_reference_sql_validates_and_runs(qid: str, sql_settings: Settings, ontology: Ontology) -> None:
    r = _run(GOLDEN[qid], sql_settings, ontology)
    assert r.row_count > 0, qid
    assert {w.code for w in r.warnings} == EXPECTED_WARNINGS.get(qid, set()), (qid, r.warnings)


def test_q1_agreement_prices(sql_settings: Settings, ontology: Ontology) -> None:
    r = _run(GOLDEN["Q1"], sql_settings, ontology)
    assert r.columns == ["AGREEMENT_NUM", "AGREEMENT_PROD_NUM", "AGREEMENT_DERIVED_EA_AMOUNT"]
    assert {row[0] for row in r.rows} == {GOLDEN_AGREEMENT} and all(row[2] > 0 for row in r.rows)


def test_q2_anchor_is_max_claim_date_not_today(sql_settings: Settings, ontology: Ontology, gold_today: Path) -> None:
    r = _run(GOLDEN["Q2"], sql_settings, ontology)
    assert r.truncated and r.row_count == 500  # many agreement x product groups
    with sqlite3.connect(gold_today) as c:
        lo = c.execute("SELECT MIN(CLAIM_PRICING_DT) FROM fact_claims").fetchone()[0]
    assert lo < date.today().isoformat()


def test_q4_margins_are_plausible(sql_settings: Settings, ontology: Ontology) -> None:
    r = _run(GOLDEN["Q4"], sql_settings, ontology)
    assert len(r.rows) == 5  # five franchises
    assert all(0 < row[3] < 100 for row in r.rows)


def test_q5_discount_tiers(sql_settings: Settings, ontology: Ontology) -> None:
    r = _run(GOLDEN["Q5"], sql_settings, ontology)
    assert {row[5] for row in r.rows} <= {"Deep", "High", "Moderate", "Low"}
    assert len({row[5] for row in r.rows}) >= 2


def test_q6_competitor_asp(sql_settings: Settings, ontology: Ontology) -> None:
    r = _run(GOLDEN["Q6"], sql_settings, ontology)
    assert all(row[1] > 0 and row[2] > 0 for row in r.rows)


def test_q7_deleted_rebate_is_excluded(sql_settings: Settings, ontology: Ontology) -> None:
    (row,) = _run(GOLDEN["Q7"], sql_settings, ontology).rows
    assert 1.0 <= row[1] <= 8.0 and row[2] > 0
    with_deleted = GOLDEN["Q7"].replace("AND ISNULL(i.AGREEMENT_DEL_IND, '') <> 'X'", "")
    (row2,) = _run(with_deleted, sql_settings, ontology).rows
    assert row2[1] > row[1]  # the deleted row changes the answer, so the exclusion matters


def test_q8_expiring_next_quarter(sql_settings: Settings, ontology: Ontology) -> None:
    rows = _run(GOLDEN["Q8"], sql_settings, ontology).rows
    start, end = next_quarter(date.today())
    assert len(rows) >= 3 and all(start.isoformat() <= r[2] <= end.isoformat() for r in rows)


# --------------------------------------------------------------------------- gate, cap, timeout, read-only


def test_nothing_runs_when_validation_fails(sql_settings: Settings, ontology: Ontology) -> None:
    with pytest.raises(SqlValidationError) as exc:
        _run("SELECT p.PRODUCT_KEY FROM dbo.dim_product AS p", sql_settings, ontology)
    assert exc.value.code == "VALIDATION_FAILED" and "COLUMN_NOT_ALLOWED" in str(exc.value)


def test_row_cap_and_truncation_flag(sql_settings: Settings, ontology: Ontology) -> None:
    small = sql_settings.model_copy(update={"QUERY_ROW_CAP": 7})
    r = _run("SELECT c.CLAIM_NUM FROM dbo.fact_claims AS c", small, ontology)
    assert r.row_count == 7 and r.truncated and "TOP 7" in r.tsql and "LIMIT 8" in r.executed_sql
    r = _run("SELECT TOP 3 c.CLAIM_NUM FROM dbo.fact_claims AS c", small, ontology)
    assert r.row_count == 3 and not r.truncated


def test_local_unsupported_feature(sql_settings: Settings, ontology: Ontology) -> None:
    sql = """SELECT DISTINCT i.AGREEMENT_PROD_NUM,
                PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY i.AGREEMENT_DERIVED_EA_AMOUNT) OVER (PARTITION BY i.AGREEMENT_PROD_NUM) AS median_price
             FROM dbo.fact_agreement_item AS i WHERE i.CONDITION_TYPE = 'ZBPR' AND ISNULL(i.AGREEMENT_DEL_IND,'') <> 'X'"""
    with pytest.raises(LocalUnsupportedError) as exc:
        _run(sql, sql_settings, ontology)
    assert exc.value.code == "LOCAL_UNSUPPORTED"


def test_timeout_interrupts_long_queries(sql_settings: Settings, ontology: Ontology) -> None:
    fast = sql_settings.model_copy(update={"QUERY_TIMEOUT_S": 1})
    heavy = """SELECT COUNT(*) AS n FROM dbo.fact_claims AS a CROSS JOIN dbo.fact_claims AS b
               WHERE a.CLAIM_NUM < b.CLAIM_NUM"""
    with pytest.raises(QueryTimeoutError):
        _run(heavy, fast, ontology)


def test_local_connection_is_read_only(gold_today: Path) -> None:
    engine = local_engine(gold_today)
    with engine.connect() as conn, pytest.raises(sa_exc.OperationalError):
        conn.exec_driver_sql("DELETE FROM dbo.fact_claims")
    with engine.connect() as conn, pytest.raises(sa_exc.OperationalError):
        conn.exec_driver_sql("CREATE TABLE dbo.x (a INTEGER)")
    with sqlite3.connect(gold_today) as c:
        assert c.execute("SELECT COUNT(*) FROM fact_claims").fetchone()[0] > 0


def test_engine_is_cached_per_source(sql_settings: Settings) -> None:
    assert gold_engine(sql_settings) is gold_engine(sql_settings)


# --------------------------------------------------------------------------- startup check


def test_startup_check_passes_on_seeded_mirror(sql_settings: Settings, ontology: Ontology) -> None:
    check_gold_ready(sql_settings, ontology)


def test_startup_check_missing_mirror(sql_settings: Settings, ontology: Ontology, tmp_path: Path) -> None:
    s = sql_settings.model_copy(update={"GOLD_DB_PATH": tmp_path / "nope.sqlite"})
    with pytest.raises(GoldNotReadyError, match="seed_gold_mirror"):
        check_gold_ready(s, ontology)


def test_startup_check_empty_mirror(sql_settings: Settings, ontology: Ontology, tmp_path: Path) -> None:
    path = tmp_path / "empty.sqlite"
    with sqlite3.connect(path) as c:
        c.execute("CREATE TABLE fact_claims (CLAIM_NUM TEXT)")
    s = sql_settings.model_copy(update={"GOLD_DB_PATH": path})
    with pytest.raises(GoldNotReadyError, match="missing"):
        check_gold_ready(s, ontology)
