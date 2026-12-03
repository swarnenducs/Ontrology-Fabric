"""Local Gold mirror (scripts/seed_gold_mirror.py): schema from the ontology, determinism, and the
semantic invariants from plan.md §5.2 / execution prompt Phase 3."""
from __future__ import annotations

import json
import sqlite3
from datetime import date, timedelta
from pathlib import Path

import pytest

from scripts.seed_gold_mirror import CLAIM_LAG_DAYS, GOLDEN_AGREEMENT, next_quarter, seed
from fabric_mcp.ontology.loader import Ontology, get_ontology
from fabric_mcp.sql.mirror_schema import UnsupportedTypeError, column_type, mirrored_entities, table_ddl

pytestmark = [pytest.mark.env_local, pytest.mark.gate_pr]

AS_OF = date(2026, 12, 3)


@pytest.fixture(scope="session")
def onto() -> Ontology:
    return get_ontology()


@pytest.fixture(scope="session")
def mirror(tmp_path_factory: pytest.TempPathFactory, onto: Ontology) -> tuple[Path, dict]:
    out = tmp_path_factory.mktemp("mirror") / "gold_dbo.sqlite"
    return out, seed(out, AS_OF, onto)


@pytest.fixture
def db(mirror: tuple[Path, dict]):
    conn = sqlite3.connect(mirror[0])
    conn.execute("ATTACH DATABASE ? AS dbo", (str(mirror[0]),))  # queries use dbo.<table>, as in Fabric
    yield conn
    conn.close()


def one(conn: sqlite3.Connection, sql: str, *params):
    return conn.execute(sql, params).fetchone()[0]


# --------------------------------------------------------------------------- schema


def test_schema_is_generated_from_the_ontology(db: sqlite3.Connection, onto: Ontology) -> None:
    tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    entities = mirrored_entities(onto)
    assert tables == {e.object_name for e in entities}
    assert len(tables) == 11  # C1
    for e in entities:
        cols = [r[1] for r in db.execute(f'PRAGMA table_info("{e.object_name}")')]
        assert cols == [a.column for a in e.attributes], e.name  # same names, same order
        untyped_keys = set(e.key_columns) - set(e.columns)
        assert not (untyped_keys & set(cols)), e.name  # C2: untyped keys are never created


def test_no_views_are_mirrored(db: sqlite3.Connection) -> None:
    assert one(db, "SELECT COUNT(*) FROM sqlite_master WHERE type='view'") == 0


def test_type_mapping() -> None:
    assert column_type("varchar(10)").affinity == "TEXT" and column_type("varchar(10)").length == 10
    assert column_type("date").affinity == "TEXT" and column_type("date").is_date
    assert column_type("decimal(18,6)").affinity == "NUMERIC" and column_type("decimal(18,6)").scale == 6
    assert column_type("bigint").affinity == "INTEGER"
    with pytest.raises(UnsupportedTypeError):
        column_type("geography")


def test_ddl_quotes_identifiers(onto: Ontology) -> None:
    ddl = table_ddl(onto.entities["Claim"])
    assert ddl.startswith('CREATE TABLE "fact_claims"') and '"CLAIM_SUB_TOTAL_2" NUMERIC' in ddl


def test_values_respect_documented_types(db: sqlite3.Connection, onto: Ontology) -> None:
    for e in mirrored_entities(onto):
        for a in e.attributes:
            ct = column_type(a.type)
            col, tbl = f'"{a.column}"', f'dbo."{e.object_name}"'
            if ct.is_text and ct.length:
                too_long = one(db, f"SELECT COUNT(*) FROM {tbl} WHERE LENGTH({col}) > ?", ct.length)
                assert too_long == 0, f"{e.name}.{a.column} exceeds {a.type}"
            if ct.is_date:
                bad = one(db, f"SELECT COUNT(*) FROM {tbl} WHERE {col} IS NOT NULL AND DATE({col}) IS NOT {col}")
                assert bad == 0, f"{e.name}.{a.column} has non-ISO dates"
            if ct.affinity in ("INTEGER", "NUMERIC"):
                bad = one(db, f"SELECT COUNT(*) FROM {tbl} WHERE {col} IS NOT NULL AND typeof({col}) NOT IN ('integer','real')")
                assert bad == 0, f"{e.name}.{a.column} has non-numeric values"


# --------------------------------------------------------------------------- determinism


def test_seed_is_deterministic(tmp_path: Path, mirror: tuple[Path, dict], onto: Ontology) -> None:
    again = seed(tmp_path / "again.sqlite", AS_OF, onto)
    assert again["tables"] == mirror[1]["tables"]  # identical row counts AND checksums
    meta = json.loads((tmp_path / "again.meta.json").read_text(encoding="utf-8"))
    assert meta["tables"] == again["tables"] and meta["as_of"] == AS_OF.isoformat()


def test_volumes_follow_plan(mirror: tuple[Path, dict]) -> None:
    rows = {t: v["rows"] for t, v in mirror[1]["tables"].items()}
    assert 120 <= rows["dim_product"] <= 160
    assert rows["dim_price_list"] == 2 * 120
    assert 280 <= rows["dim_customer"] <= 360
    assert 500 <= rows["dim_membership"] <= 700
    assert 60 <= rows["dim_agreement_header"] <= 80
    assert 20_000 <= rows["fact_claims"] <= 30_000


# --------------------------------------------------------------------------- Phase 3 invariants


def test_zbpr_skus_exist_in_dim_product(db: sqlite3.Connection) -> None:
    missing = one(db, """SELECT COUNT(*) FROM dbo.fact_agreement_item i
                        WHERE i.CONDITION_TYPE = 'ZBPR'
                          AND NOT EXISTS (SELECT 1 FROM dbo.dim_product p WHERE p.PROD_NUM = i.AGREEMENT_PROD_NUM)""")
    assert missing == 0


def test_claims_reference_real_agreements(db: sqlite3.Connection) -> None:
    orphans = one(db, """SELECT COUNT(*) FROM dbo.fact_claims c WHERE NOT EXISTS
                        (SELECT 1 FROM dbo.dim_agreement_header h WHERE h.AGREEMENT_NUM = c.CLAIM_FINALISED_AGREEMENT)""")
    assert orphans == 0


def test_claims_mostly_on_contract_with_some_off_contract(db: sqlite3.Connection) -> None:
    total = one(db, "SELECT COUNT(*) FROM dbo.fact_claims")
    on_contract = one(db, """SELECT COUNT(*) FROM dbo.fact_claims c WHERE EXISTS
        (SELECT 1 FROM dbo.fact_agreement_item i WHERE i.CONDITION_TYPE = 'ZBPR'
           AND i.AGREEMENT_NUM = c.CLAIM_FINALISED_AGREEMENT AND i.AGREEMENT_PROD_NUM = c.CLAIM_PROD_NUM)""")
    assert 0.90 <= on_contract / total < 1.0
    assert one(db, """SELECT COUNT(*) FROM dbo.fact_claims c WHERE NOT EXISTS
        (SELECT 1 FROM dbo.dim_product p WHERE p.PROD_NUM = c.CLAIM_PROD_NUM)""") == 0


def test_category_c_present_and_minor(db: sqlite3.Connection) -> None:
    share = one(db, "SELECT AVG(CASE WHEN CLAIM_CATEGORY = 'C' THEN 1.0 ELSE 0 END) FROM dbo.fact_claims")
    assert 0.01 <= share <= 0.06
    assert one(db, "SELECT COUNT(*) FROM dbo.fact_claims WHERE CLAIM_CATEGORY IS NULL") > 0  # exercises ISNULL


def test_posting_status_mostly_posted(db: sqlite3.Connection) -> None:
    share = one(db, "SELECT AVG(CASE WHEN CLAIM_POSTING_STATUS = '2' THEN 1.0 ELSE 0 END) FROM dbo.fact_claims")
    assert 0.85 <= share < 1.0


def test_latest_claim_is_anchored_in_the_past(db: sqlite3.Connection) -> None:
    latest = date.fromisoformat(one(db, "SELECT MAX(CLAIM_PRICING_DT) FROM dbo.fact_claims"))
    assert latest == AS_OF - timedelta(days=CLAIM_LAG_DAYS)
    assert latest < date.today() or AS_OF > date.today()
    earliest = date.fromisoformat(one(db, "SELECT MIN(CLAIM_PRICING_DT) FROM dbo.fact_claims"))
    assert 500 <= (latest - earliest).days <= 560  # ~18 months


def test_default_as_of_puts_latest_claim_before_today(tmp_path: Path, onto: Ontology) -> None:
    meta = seed(tmp_path / "today.sqlite", date.today(), onto)
    assert date.fromisoformat(meta["claims_end"]) < date.today()


def test_icc_codes_map_to_benchmark(db: sqlite3.Connection) -> None:
    mapped = one(db, "SELECT AVG(CASE WHEN PROD_ICC_CODE IS NOT NULL THEN 1.0 ELSE 0 END) FROM dbo.dim_product WHERE IS_CURRENT='Y'")
    assert 0.45 <= mapped <= 0.75
    unmatched = one(db, """SELECT COUNT(DISTINCT p.PROD_ICC_CODE) FROM dbo.dim_product p
        WHERE p.PROD_ICC_CODE IS NOT NULL AND NOT EXISTS
          (SELECT 1 FROM dbo.gld_clarivate_usdrg_summary g WHERE g.PROD_ID = p.PROD_ICC_CODE)""")
    assert unmatched == 0
    assert one(db, "SELECT COUNT(DISTINCT MANUFACTURER_DESC) FROM dbo.gld_clarivate_usdrg_summary") >= 3
    assert one(db, "SELECT MAX(ABS(ASP - REVENUE / UNITS)) FROM dbo.gld_clarivate_usdrg_summary") < 0.01


@pytest.mark.parametrize("table, key", [
    ("dim_product", "PROD_NUM"), ("dim_customer", "CUSTOMER_NUM"),
    ("dim_agreement_header", "AGREEMENT_NUM"), ("dim_membership", "CUSTOMER_NUM"),
])
def test_scd_history_rows_exist(db: sqlite3.Connection, table: str, key: str) -> None:
    assert one(db, f"SELECT COUNT(*) FROM dbo.{table} WHERE IS_CURRENT = 'N'") > 0
    if table != "dim_membership":
        # history makes joins fan out unless IS_CURRENT = 'Y' is applied (OI-07)
        assert one(db, f"SELECT COUNT(*) FROM (SELECT {key} FROM dbo.{table} GROUP BY {key} HAVING COUNT(*) > 1)") > 0
        assert one(db, f"SELECT COUNT(*) FROM (SELECT {key} FROM dbo.{table} WHERE IS_CURRENT='Y' GROUP BY {key} HAVING COUNT(*) > 1)") == 0


# --------------------------------------------------------------------------- pricing semantics


def test_price_architecture(db: sqlite3.Connection) -> None:
    assert one(db, "SELECT COUNT(DISTINCT PROD_CONDITION_TYPE) FROM dbo.dim_price_list") == 2
    bad = one(db, """SELECT COUNT(*) FROM dbo.dim_price_list b JOIN dbo.dim_price_list l
        ON l.PROD_NUM = b.PROD_NUM AND l.PROD_CONDITION_TYPE = 'ZBIP' AND b.PROD_CONDITION_TYPE = 'ZBBP'
        WHERE b.PROD_DERIVED_EA_BASE_PRICE >= l.PROD_DERIVED_EA_LIST_PRICE""")
    assert bad == 0
    cost_above_base = one(db, """SELECT COUNT(*) FROM dbo.dim_product_cost_cogs c JOIN dbo.dim_price_list b
        ON b.PROD_NUM = c.PROD_NUM AND b.PROD_CONDITION_TYPE = 'ZBBP'
        WHERE c.PROD_COST_DERIVED_EA >= b.PROD_DERIVED_EA_BASE_PRICE""")
    assert cost_above_base == 0


def test_cost_varies_across_periods(db: sqlite3.Connection) -> None:
    periods = one(db, "SELECT COUNT(DISTINCT PROD_FISCAL_PERIOD * 100 + PROD_CURRENT_PERIOD) FROM dbo.dim_product_cost_cogs")
    assert periods == 6
    varying = one(db, """SELECT COUNT(*) FROM (SELECT PROD_NUM, PROD_VALUATION_AREA FROM dbo.dim_product_cost_cogs
                        GROUP BY 1, 2 HAVING COUNT(DISTINCT PROD_COST_DERIVED_EA) > 1)""")
    assert varying > 0


def test_claim_plants_have_cost_rows(db: sqlite3.Connection) -> None:
    missing = one(db, """SELECT COUNT(*) FROM dbo.fact_claims c WHERE NOT EXISTS
        (SELECT 1 FROM dbo.dim_product_cost_cogs k WHERE k.PROD_NUM = c.CLAIM_PROD_NUM AND k.PROD_VALUATION_AREA = c.CLAIM_PLANT_ID)""")
    assert missing == 0


def test_zbpr_prices_between_cost_and_list_with_a_few_outliers(db: sqlite3.Connection) -> None:
    rows = db.execute("""SELECT i.AGREEMENT_DERIVED_EA_AMOUNT, l.PROD_DERIVED_EA_LIST_PRICE,
            (SELECT MIN(PROD_COST_DERIVED_EA) FROM dbo.dim_product_cost_cogs k WHERE k.PROD_NUM = i.AGREEMENT_PROD_NUM)
        FROM dbo.fact_agreement_item i JOIN dbo.dim_price_list l
          ON l.PROD_NUM = i.AGREEMENT_PROD_NUM AND l.PROD_CONDITION_TYPE = 'ZBIP'
        WHERE i.CONDITION_TYPE = 'ZBPR'""").fetchall()
    outliers = [r for r in rows if not (r[2] < r[0] < r[1])]
    assert 0 < len(outliers) <= 0.06 * len(rows)


def test_deleted_items_and_rebates_stored_times_ten(db: sqlite3.Connection) -> None:
    assert one(db, "SELECT COUNT(*) FROM dbo.fact_agreement_item WHERE AGREEMENT_DEL_IND = 'X'") > 0
    lo, hi = db.execute("""SELECT MIN(AGREEMENT_AMOUNT / 10.0), MAX(AGREEMENT_AMOUNT / 10.0) FROM dbo.fact_agreement_item
                          WHERE CONDITION_TYPE = 'ZBRP' AND IFNULL(AGREEMENT_DEL_IND,'') <> 'X'""").fetchone()
    assert 1.0 <= lo and hi <= 8.0  # percent after the documented /10.0
    # Some agreements carry a deleted ZBRP row with a different value: exclusion changes the answer (golden Q7).
    assert one(db, """SELECT COUNT(DISTINCT AGREEMENT_NUM) FROM dbo.fact_agreement_item
                     WHERE CONDITION_TYPE = 'ZBRP' AND AGREEMENT_DEL_IND = 'X'""") > 0


def test_every_agreement_has_each_condition_family(db: sqlite3.Connection) -> None:
    per_type = dict(db.execute("""SELECT CONDITION_TYPE, COUNT(DISTINCT AGREEMENT_NUM) FROM dbo.fact_agreement_item
                                  GROUP BY CONDITION_TYPE"""))
    agreements = one(db, "SELECT COUNT(DISTINCT AGREEMENT_NUM) FROM dbo.dim_agreement_header")
    assert {k: per_type.get(k) for k in ("ZBPR", "ZBGP", "ZBDT", "ZBCT", "ZBRP", "ZBTR")} == dict.fromkeys(
        ("ZBPR", "ZBGP", "ZBDT", "ZBCT", "ZBRP", "ZBTR"), agreements)
    assert set(per_type) <= {"ZBPR", "ZBGP", "ZBDT", "ZBCT", "ZBRP", "ZBTR"}  # ZBIP/ZBBP live in dim_price_list


# --------------------------------------------------------------------------- golden-question fixtures


def test_golden_agreement_has_zbpr_prices(db: sqlite3.Connection) -> None:
    assert one(db, "SELECT COUNT(*) FROM dbo.dim_agreement_header WHERE AGREEMENT_NUM = ? AND IS_CURRENT='Y'", GOLDEN_AGREEMENT) == 1
    assert one(db, "SELECT COUNT(*) FROM dbo.fact_agreement_item WHERE AGREEMENT_NUM = ? AND CONDITION_TYPE='ZBPR'", GOLDEN_AGREEMENT) >= 10


def test_base_level_6_agreement_exists(db: sqlite3.Connection) -> None:
    assert one(db, "SELECT COUNT(*) FROM dbo.dim_agreement_header WHERE AGREEMENT_DESC = 'BASE LEVEL 6' AND IS_CURRENT='Y'") == 1


def test_some_agreements_expire_next_quarter(db: sqlite3.Connection) -> None:
    start, end = next_quarter(AS_OF)
    n = one(db, """SELECT COUNT(*) FROM dbo.dim_agreement_header
                  WHERE IS_CURRENT = 'Y' AND AGREEMENT_VALID_TO_DT BETWEEN ? AND ?""", start.isoformat(), end.isoformat())
    assert n >= 3


def test_membership_bridge_resolves_end_customers(db: sqlite3.Connection) -> None:
    """Canonical path agreement_to_end_customer runs on the mirror and finds current end customers."""
    n = one(db, """SELECT COUNT(DISTINCT c.CUSTOMER_NUM)
        FROM dbo.dim_agreement_header a
        JOIN dbo.fact_agreement_item i ON i.AGREEMENT_NUM = a.AGREEMENT_NUM AND i.CONDITION_TYPE = 'ZBGP'
        JOIN dbo.dim_membership m ON m.TRADE_ORG = i.CUSTOMER_NUM AND m.IS_CURRENT = 'Y'
        JOIN dbo.dim_customer c ON c.CUSTOMER_NUM = m.CUSTOMER_NUM AND c.IS_CURRENT = 'Y'
        WHERE a.AGREEMENT_NUM = ? AND a.IS_CURRENT = 'Y'""", GOLDEN_AGREEMENT)
    assert n > 0


def test_trade_orgs_are_customer_records(db: sqlite3.Connection) -> None:
    """Needed for the documented trade-organization enrichment join (Membership.TRADE_ORG = Customer.CUSTOMER_NUM)."""
    missing = one(db, """SELECT COUNT(DISTINCT m.TRADE_ORG) FROM dbo.dim_membership m WHERE NOT EXISTS
        (SELECT 1 FROM dbo.dim_customer c WHERE c.CUSTOMER_NUM = m.TRADE_ORG)""")
    assert missing == 0


def test_golden_sku_exists(db: sqlite3.Connection) -> None:
    assert one(db, "SELECT COUNT(*) FROM dbo.dim_product WHERE PROD_NUM LIKE '%12345' AND IS_CURRENT='Y'") >= 1


def test_new_launch_products_exist(db: sqlite3.Connection) -> None:
    recent = (AS_OF - timedelta(days=365)).isoformat()
    assert one(db, "SELECT COUNT(*) FROM dbo.dim_product WHERE IS_CURRENT='Y' AND PROD_REC_CREATION_DT >= ?", recent) > 0


def test_agreement_exception_uses_documented_bigint(db: sqlite3.Connection) -> None:
    assert one(db, "SELECT COUNT(*) FROM dbo.dim_agreement_exception WHERE typeof(AGREEMENT_NUM) <> 'integer'") == 0
