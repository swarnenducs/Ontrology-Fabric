"""Create the local Gold mirror (data/gold_dbo.sqlite) and fill it with deterministic synthetic data.

* DDL comes from the ontology (fabric_mcp/sql/mirror_schema.py): the 11 entity tables, typed attributes only.
* Data follows plan.md §5.2. Everything is seeded (random.Random(42), Faker.seed_instance(42)) and
  anchored to ``--as-of`` (default: today): the latest claim date is ``as_of - 45 days``. The same
  ``--as-of`` always produces byte-identical tables; the checksums are written to the meta file.
* Code values are used only where the ontology documents their meaning: posting status '2', category
  'C', deletion indicator 'X', IS_CURRENT 'Y'/'N' and the condition types. Every other coded column gets
  opaque placeholder codes (e.g. AGREEMENT_RELEASE_STATUS 'R1'), which carry no meaning.
* All names (customers, manufacturers, franchises, products) are fictional.

Usage:
    python scripts/seed_gold_mirror.py [--as-of YYYY-MM-DD] [--out data/gold_dbo.sqlite]
"""
from __future__ import annotations

import argparse
import calendar
import hashlib
import json
import os
import random
import sqlite3
import sys
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from faker import Faker  # noqa: E402

from fabric_mcp.ontology.loader import Ontology, get_ontology  # noqa: E402
from fabric_mcp.sql.mirror_schema import mirror_ddl, mirrored_entities  # noqa: E402

SEED = 42
GENERATOR_VERSION = 1
CLAIM_LAG_DAYS = 45  # latest claim is this many days before as_of (MAX-date anchor, plan §5.2)
CLAIM_MONTHS = 18
TARGET_CLAIM_LINES = 25_000
FAR_FUTURE = date(9999, 12, 31)
SALES_ORG = "1000"
GOLDEN_AGREEMENT = "0000012345"  # golden Q1
GOLDEN_SKU = 12345  # golden Q10 ("SKU 12345")
BASE6_DESC = "BASE LEVEL 6"  # documented Base-6 logic


# --------------------------------------------------------------------------- helpers


def pad(n: int, width: int) -> str:
    return str(n).zfill(width)


def iso(d: date | None) -> str | None:
    return d.isoformat() if d else None


def money(x: float) -> float:
    return round(x, 6)


def add_months(d: date, months: int) -> date:
    y, m = divmod(d.month - 1 + months, 12)
    year, month = d.year + y, m + 1
    return date(year, month, min(d.day, calendar.monthrange(year, month)[1]))


def next_quarter(d: date) -> tuple[date, date]:
    q_start_month = 3 * ((d.month - 1) // 3) + 1
    start = add_months(date(d.year, q_start_month, 1), 3)
    end = add_months(start, 3) - timedelta(days=1)
    return start, end


@dataclass
class Product:
    num: str
    icc: str | None
    uom: str
    each_per_uom: float
    franchise: tuple[str, str]
    list_ea: float = 0.0
    base_ea: float = 0.0
    plants: list[str] = field(default_factory=list)
    cost_ea: dict[str, float] = field(default_factory=dict)  # plant -> latest cost per EA


@dataclass
class Agreement:
    num: str
    valid_from: date
    valid_to: date
    region: str
    zbpr: dict[str, float] = field(default_factory=dict)  # SKU -> live agreement price per EA
    trade_orgs: list[str] = field(default_factory=list)
    distributors: list[str] = field(default_factory=list)


class Generator:
    def __init__(self, onto: Ontology, as_of: date) -> None:
        self.onto = onto
        self.as_of = as_of
        self.rng = random.Random(SEED)
        self.fake = Faker("en_US")
        self.fake.seed_instance(SEED)
        self.claims_end = as_of - timedelta(days=CLAIM_LAG_DAYS)
        self.claims_start = add_months(self.claims_end, -CLAIM_MONTHS) + timedelta(days=1)
        self.rows: dict[str, list[dict[str, Any]]] = defaultdict(list)
        self.products: list[Product] = []
        self.agreements: list[Agreement] = []
        self.trade_orgs: list[str] = []
        self.distributors: list[str] = []
        self.end_customers: list[str] = []
        self.customer_cot: dict[str, str] = {}
        self.members_by_trade_org: dict[str, list[str]] = defaultdict(list)
        self.regions = ["Region North", "Region South", "Region East", "Region West"]
        self.cot_codes = ["C1", "C2", "C3", "C4", "C5"]
        self.plants = ["P100", "P200", "P300"]

    def u(self, a: float, b: float) -> float:
        return self.rng.uniform(a, b)

    def day_between(self, a: date, b: date) -> date:
        return a + timedelta(days=self.rng.randint(0, max(0, (b - a).days)))

    # ----------------------------------------------------------------------- products

    def gen_products(self) -> None:
        franchises = [("F10", "Franchise Alpha"), ("F20", "Franchise Beta"), ("F30", "Franchise Gamma"),
                      ("F40", "Franchise Delta"), ("F50", "Franchise Epsilon")]
        icc_pool = [f"ICC{pad(i, 5)}" for i in range(1, 41)]
        uoms = [("EA", 1.0), ("BX", 10.0), ("CS", 50.0), ("CS", 100.0)]
        nouns = ["Dressing", "Pouch", "Catheter", "Barrier", "Wafer", "Tube", "Kit", "Pad", "Strip", "Seal"]
        numbers = [GOLDEN_SKU] + [100000 + i for i in range(1, 120)]
        for i, n in enumerate(numbers):
            f_code, f_desc = franchises[i % len(franchises)]
            g = 1 + (i // 5) % 3
            s = 1 + (i // 15) % 2
            dgrp = 1 + (i // 30) % 2
            uom, each = self.rng.choice(uoms)
            icc = icc_pool[i % len(icc_pool)] if self.rng.random() < 0.6 else None
            p = Product(pad(n, 18), icc, uom, each, (f_code, f_desc))
            self.products.append(p)
            created = (self.day_between(self.as_of - timedelta(days=300), self.as_of - timedelta(days=30))
                       if self.rng.random() < 0.12 else
                       self.day_between(date(2012, 1, 1), self.as_of - timedelta(days=500)))
            desc = f"{self.rng.choice(nouns)} {f_desc.split()[1]} {self.rng.randint(5, 30)}x{self.rng.randint(5, 30)}"
            row = {
                "PROD_NUM": p.num, "PROD_ID": f"PID-{n}", "PROD_DESC": desc, "PROD_ALT_DESC": desc.upper(),
                "PROD_ICC_CODE": icc, "PROD_STATUS": "S1", "PROD_HIERARCHY": f"{f_code}G{g}S{s}D{dgrp}",
                "PROD_MAJOR_GRP_CD": f_code, "PROD_MAJOR_GRP_DESC": f_desc,
                "PROD_GRP_CD": f"{f_code}G{g}", "PROD_GRP_DESC": f"{f_desc} Group {g}",
                "PROD_SUB_GRP_CD": f"{f_code}G{g}S{s}", "PROD_SUB_GRP_DESC": f"{f_desc} Group {g} Subgroup {s}",
                "PROD_DETAIL_GRP_CD": f"{f_code}G{g}S{s}D{dgrp}",
                "PROD_DETAIL_GRP_DESC": f"{f_desc} Group {g} Subgroup {s} Detail {dgrp}",
                "PROD_UOM": uom, "PROD_EACH_PER_UOM": each, "PROD_UOM_PER_CASE": float(self.rng.choice([1, 4, 10, 20])),
                "PROD_SALES_ORG": SALES_ORG, "PROD_DIST_CHANNEL": "10", "PROD_REC_CREATION_DT": iso(created),
            }
            if i % 6 == 0:  # ~20 SKUs with an SCD history row
                change = self.day_between(date(2022, 1, 1), self.claims_start)
                old = dict(row, PROD_DESC=desc + " (old)", PROD_HIERARCHY=row["PROD_HIERARCHY"] + "H",
                           EFFECTIVE_FROM_DT=iso(created), EFFECTIVE_TO_DT=iso(change - timedelta(days=1)), IS_CURRENT="N")
                self.rows["dim_product"].append(old)
                row |= {"EFFECTIVE_FROM_DT": iso(change)}
            else:
                row |= {"EFFECTIVE_FROM_DT": iso(created)}
            row |= {"EFFECTIVE_TO_DT": iso(FAR_FUTURE), "IS_CURRENT": "Y"}
            self.rows["dim_product"].append(row)

    def gen_price_list(self) -> None:
        for p in self.products:
            p.list_ea = money(self.u(5, 500))
            p.base_ea = money(p.list_ea * self.u(0.75, 0.92))
            for cond, ea in (("ZBIP", p.list_ea), ("ZBBP", p.base_ea)):
                self.rows["dim_price_list"].append({
                    "PROD_NUM": p.num, "PROD_CONDITION_TYPE": cond,
                    "PROD_LIST_PRICE": money(p.list_ea * p.each_per_uom) if cond == "ZBIP" else None,
                    "PROD_BASE_PRICE": money(p.base_ea * p.each_per_uom) if cond == "ZBBP" else None,
                    "PROD_DERIVED_EA_LIST_PRICE": ea if cond == "ZBIP" else None,
                    "PROD_DERIVED_EA_BASE_PRICE": ea if cond == "ZBBP" else None,
                    "PROD_CONDITION_UNIT": p.uom, "PROD_CURRENCY": "USD", "PROD_SALES_ORG": SALES_ORG,
                    "PROD_DIST_CHANNEL": "10", "PROD_VALID_FROM_DT": "2020-01-01", "PROD_VALID_TO_DT": iso(FAR_FUTURE),
                })

    def gen_costs(self) -> None:
        last = date(self.claims_end.year, self.claims_end.month, 1)
        periods = [add_months(last, -k) for k in range(5, -1, -1)]  # 6 fiscal periods, oldest first
        for p in self.products:
            p.plants = sorted(self.rng.sample(self.plants, self.rng.choice([2, 3])))
            for plant in p.plants:
                level = p.base_ea * self.u(0.35, 0.55)
                control = self.rng.choice(["S", "V"])
                for per in periods:
                    level *= self.u(0.96, 1.05)  # drifts, so "latest period" matters
                    cost = money(min(level, p.base_ea * 0.95))
                    unit = money(cost * p.each_per_uom)
                    self.rows["dim_product_cost_cogs"].append({
                        "PROD_NUM": p.num, "PROD_VALUATION_AREA": plant,
                        "PROD_FISCAL_PERIOD": per.year, "PROD_CURRENT_PERIOD": per.month,
                        "PROD_PRICE_CONTROL": control, "PROD_STANDARD_PRICE": f"{unit:.2f}",
                        "PROD_MOVING_AVG_PRICE": f"{unit * self.u(0.97, 1.03):.2f}",
                        "PROD_COST_DERIVED_EA": cost, "PROD_COST_DERIVED_UNIT": unit, "PROD_PRICE_UNIT": 1.0,
                    })
                p.cost_ea[plant] = cost

    # ----------------------------------------------------------------------- customers

    def _customer_row(self, num: str, name: str, group: str, cot: str, region: str) -> dict[str, Any]:
        f = self.fake
        return {
            "CUSTOMER_NUM": num, "CUSTOMER_ID": f"CID{num[-6:]}", "CUSTOMER_NAME1": name[:120],
            "CUSTOMER_NAME2": None, "CUSTOMER_DESC": name[:100], "CUSTOMER_ACCOUNT_GROUP": group,
            "CUSTOMER_CONDITION_GROUP_1": cot, "CUSTOMER_CONDITION_GROUP_2": None, "CUSTOMER_CONDITION_GROUP_3": None,
            "CUSTOMER_COUNTRY": "US", "COUNTRY_SHORT_DESC": "United States",
            "CUSTOMER_STREET": f.street_address()[:120], "CUSTOMER_CITY": f.city()[:100], "CUSTOMER_DISTRICT": None,
            "CUSTOMER_REGION": f.state_abbr(), "CUSTOMER_POSTAL_CD": f.zipcode(),
            "CUSTOMER_TELEPHONE": f"{self.rng.randint(200, 999)}-555-{self.rng.randint(0, 9999):04d}",
            "CUSTOMER_LANG": "EN", "REGION_NAME": region,
        }

    def gen_customers(self) -> None:
        start = date(2015, 1, 1)
        specs: list[tuple[str, str, str, str]] = []
        for i in range(1, 21):
            specs.append((pad(900000 + i, 10), f"Purchasing Group {i:02d}", "Z002", ""))
        for i in range(1, 11):
            specs.append((pad(800000 + i, 10), f"Distributor {chr(64 + i)}", "Z003", ""))
        for i in range(1, 271):
            specs.append((pad(100000 + i, 10), f"{self.fake.last_name()} {self.rng.choice(['Clinic', 'Care Center', 'Health', 'Medical'])}", "Z001",
                          self.rng.choice(self.cot_codes)))
        for k, (num, name, group, cot) in enumerate(specs):
            region = self.regions[k % len(self.regions)]
            row = self._customer_row(num, name, group, cot or None, region)
            if group == "Z002":
                self.trade_orgs.append(num)
            elif group == "Z003":
                self.distributors.append(num)
            else:
                self.end_customers.append(num)
                self.customer_cot[num] = cot
            if group == "Z001" and k % 9 == 0:  # SCD history (~30 rows)
                change = self.day_between(date(2021, 1, 1), self.claims_start)
                self.rows["dim_customer"].append(dict(row, CUSTOMER_NAME1=name + " (former)", REGION_NAME=self.regions[(k + 1) % 4],
                                                      EFFECTIVE_FROM_DT=iso(start), EFFECTIVE_TO_DT=iso(change - timedelta(days=1)),
                                                      IS_CURRENT="N"))
                row |= {"EFFECTIVE_FROM_DT": iso(change)}
            else:
                row |= {"EFFECTIVE_FROM_DT": iso(start)}
            row |= {"EFFECTIVE_TO_DT": iso(FAR_FUTURE), "IS_CURRENT": "Y"}
            self.rows["dim_customer"].append(row)

    def gen_memberships(self) -> None:
        for c in self.end_customers:
            orgs = self.rng.sample(self.trade_orgs, self.rng.choice([1, 2, 2, 3]))
            for org in orgs:
                eff = self.day_between(date(2019, 1, 1), self.claims_start)
                expired = self.rng.random() < 0.08
                end = self.day_between(self.claims_start, self.as_of - timedelta(days=10)) if expired else FAR_FUTURE
                self.rows["dim_membership"].append(self._membership(c, org, eff, end, "N" if expired else "Y"))
                if not expired:
                    self.members_by_trade_org[org].append(c)
            if self.rng.random() < 0.12:  # an old, closed membership row
                org = self.rng.choice(self.trade_orgs)
                self.rows["dim_membership"].append(self._membership(c, org, date(2016, 1, 1), date(2018, 12, 31), "N"))

    def _membership(self, cust: str, org: str, start: date, end: date, current: str) -> dict[str, Any]:
        return {
            "CUSTOMER_NUM": cust, "TRADE_ORG": org,
            "CUSTOMER_MEMBERSHIP_DESC": f"Entity Type {'ABCD'[int(cust) % 4]}",
            "MEM_CLASS_OF_TRADE": self.customer_cot[cust], "MEM_GPO_ID": f"G{org[-4:]}", "MEM_DHC_ID": f"D{cust[-6:]}",
            "MEM_TYPE": "MT01", "MEM_TIER": f"T{1 + int(cust) % 3}", "MEM_SALES_ORG": SALES_ORG,
            "MEM_EFF_START_DT": iso(start), "MEM_EFF_END_DT": iso(end),
            "MEM_VALID_FROM_DT": iso(start), "MEM_VALID_TO_DT": iso(end), "IS_CURRENT": current,
        }

    # ----------------------------------------------------------------------- agreements

    def gen_agreements(self) -> None:
        nq_start, nq_end = next_quarter(self.as_of)
        for k in range(60):
            num = pad(12345 + k, 10)
            valid_from = self.day_between(self.claims_start - timedelta(days=700), self.claims_start - timedelta(days=30))
            if k in (3, 9, 15, 21, 27, 33):
                valid_to = self.day_between(nq_start, nq_end)  # expiring next calendar quarter (golden Q8)
            elif k in (40, 41, 42, 43, 44):
                valid_to = self.day_between(self.claims_end - timedelta(days=200), self.as_of - timedelta(days=5))
            else:
                valid_to = self.day_between(nq_end + timedelta(days=30), self.as_of + timedelta(days=900))
            region = self.regions[k % 4]
            ag = Agreement(num, valid_from, valid_to, region)
            self.agreements.append(ag)
            desc = BASE6_DESC if k == 1 else f"Agreement {num[-5:]} {region.split()[1]}"
            row = {
                "AGREEMENT_KEY": 10_000 + k, "AGREEMENT_HDR_ID": f"HDR{num}", "AGREEMENT_NUM": num,
                "AGREEMENT_DESC": desc, "AGREEMENT_EXT_DESC": f"{desc} ext", "AGREEMENT_CONTROL_NUM": f"CTL-{num[-6:]}",
                "AGREEMENT_COMPANY_CD": SALES_ORG, "AGREEMENT_CURRENCY": "USD",
                "AGREEMENT_GRP_CD": f"G{k % 3 + 1}", "AGREEMENT_GRP_DESC": f"Group {k % 3 + 1}",
                "AGREEMENT_SUB_GRP_CD": f"S{k % 2 + 1}", "AGREEMENT_REASON_CD": f"R{k % 4 + 1}",
                "AGREEMENT_REASON_DESC": f"Reason {k % 4 + 1}", "AGREEMENT_TACTIC_CD": f"T{k % 3 + 1:03d}",
                "AGREEMENT_TACTIC_DESC": f"Tactic {k % 3 + 1}", "AGREEMENT_TYPE_CD": f"Y{k % 2 + 1:03d}",
                "AGREEMENT_TYPE_DESC": f"Type {k % 2 + 1}", "AGREEMENT_RELEASE_STATUS": "R" if k % 5 else "Q",
                "AGREEMENT_SALES_ORG": SALES_ORG, "AGREEMENT_MASS_REF": None,
                "AGREEMENT_VALID_FROM_DT": iso(valid_from), "AGREEMENT_VALID_TO_DT": iso(valid_to), "REGION_NAME": region,
            }
            if k % 6 == 5:  # SCD history (~10 rows): an older version with a different end date
                change = self.day_between(valid_from + timedelta(days=30), self.claims_start)
                self.rows["dim_agreement_header"].append(dict(
                    row, AGREEMENT_KEY=20_000 + k, AGREEMENT_VALID_TO_DT=iso(change - timedelta(days=1)),
                    AGREEMENT_DESC=desc + " v1", EFFECTIVE_FROM_DT=iso(valid_from),
                    EFFECTIVE_TO_DT=iso(change - timedelta(days=1)), IS_CURRENT="N"))
                row |= {"EFFECTIVE_FROM_DT": iso(change)}
            else:
                row |= {"EFFECTIVE_FROM_DT": iso(valid_from)}
            row |= {"EFFECTIVE_TO_DT": iso(FAR_FUTURE), "IS_CURRENT": "Y"}
            self.rows["dim_agreement_header"].append(row)
            self._agreement_items(ag, base6=(k == 1), deleted_rebate=(k % 10 == 2))
            self._partners(ag)
        for ag in self.rng.sample(self.agreements[5:], 3):
            self.rows["dim_agreement_exception"].append({"AGREEMENT_NUM": int(ag.num), "SALES_ORG": SALES_ORG})

    def _item(self, ag: Agreement, cond: str, **values: Any) -> dict[str, Any]:
        row = {
            "AGREEMENT_NUM": ag.num, "AGREEMENT_PROD_NUM": None, "CUSTOMER_NUM": None, "CONDITION_TYPE": cond,
            "AGREEMENT_AMOUNT": None, "AGREEMENT_DERIVED_EA_AMOUNT": None, "AGREEMENT_QUANTITY": None,
            "AGREEMENT_SALES_COMMITMENT": None, "AGREEMENT_MARKET_SHARE": None, "AGREEMENT_CONDITION_GROUP_1": None,
            "AGREEMENT_CONTRACT_TYPE": "CT01", "AGREEMENT_CONTRACT_DESC": "Contract type 01", "AGREEMENT_DEL_IND": None,
            "AGREEMENT_UOM": None, "AGREEMENT_VALID_FROM_DT": iso(ag.valid_from), "AGREEMENT_VALID_TO_DT": iso(ag.valid_to),
            "AGREEMENT_SALES_ORG": SALES_ORG,
        }
        row.update(values)
        return row

    def _agreement_items(self, ag: Agreement, *, base6: bool, deleted_rebate: bool) -> None:
        items = self.rows["fact_agreement_item"]
        skus = self.rng.sample(self.products, 40 if base6 else self.rng.randint(10, 40))
        if ag.num == GOLDEN_AGREEMENT and self.products[0] not in skus:
            skus[0] = self.products[0]
        for p in skus:
            price = min(p.base_ea * self.u(0.80, 1.05), p.list_ea * 0.99)
            if self.rng.random() < 0.02:  # deliberate outliers for anomaly questions
                price = p.list_ea * self.u(1.2, 1.5) if self.rng.random() < 0.5 else min(p.cost_ea.values()) * self.u(0.6, 0.8)
            price = money(price)
            deleted = self.rng.random() < 0.03
            items.append(self._item(ag, "ZBPR", AGREEMENT_PROD_NUM=p.num, AGREEMENT_AMOUNT=money(price * p.each_per_uom),
                                    AGREEMENT_DERIVED_EA_AMOUNT=price, AGREEMENT_QUANTITY=float(self.rng.randint(10, 500)),
                                    AGREEMENT_SALES_COMMITMENT=money(self.u(10_000, 500_000)),
                                    AGREEMENT_MARKET_SHARE=str(self.rng.choice([50, 60, 70, 80, 90])),
                                    AGREEMENT_UOM=p.uom, AGREEMENT_DEL_IND="X" if deleted else None))
            if not deleted:
                ag.zbpr[p.num] = price
        ag.trade_orgs = self.rng.sample(self.trade_orgs, self.rng.randint(1, 3))
        for org in ag.trade_orgs:
            items.append(self._item(ag, "ZBGP", CUSTOMER_NUM=org))
        ag.distributors = self.rng.sample(self.distributors, self.rng.randint(1, 3))
        for d in ag.distributors:
            items.append(self._item(ag, "ZBDT", CUSTOMER_NUM=d))
        for cot in self.rng.sample(self.cot_codes, self.rng.randint(1, 2)):
            items.append(self._item(ag, "ZBCT", AGREEMENT_CONDITION_GROUP_1=cot))
        rebate_pct = round(self.u(1.0, 8.0), 1)
        if deleted_rebate:  # a deleted rebate row with a different value: must be excluded (golden Q7)
            items.append(self._item(ag, "ZBRP", AGREEMENT_AMOUNT=money((rebate_pct + 5.0) * 10), AGREEMENT_DEL_IND="X"))
        items.append(self._item(ag, "ZBRP", AGREEMENT_AMOUNT=money(rebate_pct * 10)))  # stored x10 (ontology / 10.0)
        items.append(self._item(ag, "ZBTR", AGREEMENT_AMOUNT=money(round(self.u(0.5, 3.0), 2))))

    def _partners(self, ag: Agreement) -> None:
        for i, cust in enumerate([*ag.trade_orgs[:1], *self.rng.sample(self.end_customers, self.rng.randint(0, 2))]):
            self.rows["dim_agreement_partner"].append({
                "AGREEMENT_NUM": ag.num, "AGREEMENT_PARTNER_CUSTOMER_NUM": cust,
                "AGREEMENT_PARTNER_FUNCTION": ["P1", "P2", "P3"][i % 3],
                "AGREEMENT_PARTNER_VALID_FROM_DT": iso(ag.valid_from), "AGREEMENT_PARTNER_VALID_TO_DT": iso(ag.valid_to),
                "REGION_NAME": ag.region,
            })

    # ----------------------------------------------------------------------- claims

    def gen_claims(self) -> None:
        claims = self.rows["fact_claims"]
        by_num = {p.num: p for p in self.products}
        active = [a for a in self.agreements if a.zbpr and a.valid_to >= self.claims_start]
        weights = [1.0 + (5.0 if a.num == GOLDEN_AGREEMENT else 0.0) for a in active]
        doc = 5_000_000
        posted_docs: list[tuple[str, str]] = []
        while len(claims) < TARGET_CLAIM_LINES:
            ag = self.rng.choices(active, weights)[0]
            lo, hi = max(self.claims_start, ag.valid_from), min(self.claims_end, ag.valid_to)
            if lo > hi:
                continue
            day = self.day_between(lo, hi)
            members = [m for org in ag.trade_orgs for m in self.members_by_trade_org[org]]
            bill_to = self.rng.choice(members or self.end_customers)
            ship_to = bill_to if self.rng.random() < 0.85 else self.rng.choice(self.end_customers)
            dist = self.rng.choice(ag.distributors)
            doc += 1
            category = "C" if self.rng.random() < 0.03 else ("A" if self.rng.random() < 0.07 else None)
            status = "2" if self.rng.random() < 0.92 else "1"
            for line in range(self.rng.randint(1, 5)):
                if self.rng.random() < 0.95:
                    sku = self.rng.choice(sorted(ag.zbpr))
                    price = ag.zbpr[sku]
                else:  # off-contract purchase
                    sku = self.rng.choice(self.products).num
                    price = by_num[sku].list_ea * self.u(0.9, 1.0)
                p = by_num[sku]
                qty = float(self.rng.randint(1, 50))
                qty_ea = qty * p.each_per_uom
                sub2 = money(qty_ea * price * self.u(0.98, 1.02))
                original = self.rng.choice(posted_docs) if category == "C" and posted_docs else (None, None)
                claims.append({
                    "CLAIM_NUM": pad(doc, 10), "CLAIM_ITEM": pad((line + 1) * 10, 6),
                    "CLAIM_FINALISED_AGREEMENT": ag.num, "CLAIM_ORIGINAL_AGREEMENT": ag.num,
                    "CLAIM_PROD_NUM": sku, "CLAIM_BILL_TO_CUSTOMER": bill_to, "CLAIM_SHIP_TO_CUSTOMER": ship_to,
                    "CLAIM_SOLD_TO_PARTY": bill_to, "AGREEMENT_REQUESTED_BY_DIST": dist, "CLAIM_SUBMITTED_BY": "EDI01",
                    "CLAIM_PRICING_DT": iso(day), "CLAIM_BILLING_DT": iso(min(day + timedelta(days=self.rng.randint(0, 5)), self.claims_end)),
                    "CLAIM_POSTING_STATUS": status, "CLAIM_CATEGORY": category,
                    "CLAIM_DERIVED_EA_QTY": money(qty_ea), "CLAIM_QUANTITY": qty,
                    "CLAIM_NET_PRICE": money(price * p.each_per_uom),
                    "CLAIM_SUB_TOTAL_1": money(qty_ea * p.list_ea), "CLAIM_SUB_TOTAL_2": sub2,
                    "CLAIM_TOTAL_AMOUNT": sub2, "CLAIM_PLANT_ID": self.rng.choice(p.plants), "CLAIM_SALES_ORG": SALES_ORG,
                    "ORIGINAL_CLAIM_DOCUMENT": original[0], "ORIGINAL_CLAIM_LINE_ITEM": original[1],
                })
                if category is None and status == "2":
                    posted_docs.append((pad(doc, 10), pad((line + 1) * 10, 6)))
        # Pin the anchor: the latest pricing date is exactly claims_end (MAX-date anchor tests).
        open_on_end = {a.num for a in self.agreements if a.valid_from <= self.claims_end <= a.valid_to}
        latest = max((r for r in claims if r["CLAIM_FINALISED_AGREEMENT"] in open_on_end), key=lambda r: r["CLAIM_PRICING_DT"])
        latest["CLAIM_PRICING_DT"] = latest["CLAIM_BILLING_DT"] = iso(self.claims_end)

    # ----------------------------------------------------------------------- market benchmark

    def gen_benchmark(self) -> None:
        manufacturers = ["Manufacturer A", "Manufacturer B", "Manufacturer C", "Manufacturer D", "Manufacturer E"]
        list_by_icc: dict[str, float] = {}
        for p in self.products:
            if p.icc:
                list_by_icc.setdefault(p.icc, p.list_ea)
        first = add_months(date(self.claims_end.year, self.claims_end.month, 1), -23)
        months = [add_months(first, k) for k in range(24)]
        for icc in sorted(list_by_icc):
            for mfr in self.rng.sample(manufacturers, 2):
                asp_level = list_by_icc[icc] * self.u(0.7, 1.1)
                for m in months:
                    units = money(float(self.rng.randint(100, 5000)))
                    asp = money(asp_level * self.u(0.95, 1.05))
                    self.rows["gld_clarivate_usdrg_summary"].append({
                        "YEAR": str(m.year), "MONTH": f"{m.month:02d}", "QUARTER": f"Q{(m.month - 1) // 3 + 1}",
                        "CLASS_OF_TRADE_GRP": f"COT Group {'AB'[int(icc[-1]) % 2]}", "MANUFACTURER_DESC": mfr,
                        "PROD_ID": icc, "PROD_DESC": f"{mfr} item {icc}", "UNSPSC_CODE": 42_000_000 + int(icc[-5:]),
                        "REVENUE": money(asp * units), "UNITS": units, "ASP": asp,
                        "MARKET": f"Market {int(icc[-5:]) % 4 + 1}", "MARKET_CHANNEL": "Channel 1", "SALES_ORG": SALES_ORG,
                    })

    def generate(self) -> dict[str, list[dict[str, Any]]]:
        self.gen_products()
        self.gen_price_list()
        self.gen_costs()
        self.gen_customers()
        self.gen_memberships()
        self.gen_agreements()
        self.gen_claims()
        self.gen_benchmark()
        return self.rows


# --------------------------------------------------------------------------- write + checksum


def table_checksum(conn: sqlite3.Connection, table: str, columns: list[str]) -> str:
    cols = ", ".join(f'"{c}"' for c in columns)
    h = hashlib.sha256()
    for row in conn.execute(f'SELECT {cols} FROM "{table}" ORDER BY {cols}'):
        h.update(repr(row).encode("utf-8"))
    return h.hexdigest()


def seed(out: Path, as_of: date, onto: Ontology | None = None) -> dict[str, Any]:
    """Build the mirror at ``out`` (atomically) and return the meta (counts + checksums)."""
    onto = onto or get_ontology()
    rows = Generator(onto, as_of).generate()
    entities = mirrored_entities(onto)
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(out.suffix + ".tmp")
    tmp.unlink(missing_ok=True)
    conn = sqlite3.connect(tmp)
    meta: dict[str, Any] = {"generator_version": GENERATOR_VERSION, "seed": SEED, "as_of": as_of.isoformat(),
                            "claims_end": (as_of - timedelta(days=CLAIM_LAG_DAYS)).isoformat(), "tables": {}}
    try:
        with conn:
            for ddl in mirror_ddl(onto):
                conn.execute(ddl)
            for e in entities:
                cols = list(e.columns)
                data = rows.get(e.object_name, [])
                for r in data:
                    extra, missing = set(r) - set(cols), set(cols) - set(r)
                    if extra or missing:
                        raise ValueError(f"{e.object_name}: row keys do not match the ontology "
                                         f"(extra={sorted(extra)}, missing={sorted(missing)})")
                placeholders = ", ".join("?" for _ in cols)
                conn.executemany(f'INSERT INTO "{e.object_name}" VALUES ({placeholders})', ([r[c] for c in cols] for r in data))
        for e in entities:
            cols = list(e.columns)
            meta["tables"][e.object_name] = {
                "rows": conn.execute(f'SELECT COUNT(*) FROM "{e.object_name}"').fetchone()[0],
                "sha256": table_checksum(conn, e.object_name, cols),
            }
    finally:
        conn.close()
    os.replace(tmp, out)
    out.with_suffix(".meta.json").write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
    return meta


def main(argv: list[str] | None = None) -> int:
    from fabric_mcp.config import get_settings

    settings = get_settings()
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--as-of", type=date.fromisoformat, default=date.today())
    parser.add_argument("--out", type=Path, default=settings.resolve(settings.GOLD_DB_PATH))
    args = parser.parse_args(argv)
    meta = seed(args.out, args.as_of, get_ontology(settings))
    print(f"wrote {args.out} (as_of {meta['as_of']}, latest claim {meta['claims_end']})")
    for table, info in meta["tables"].items():
        print(f"  {table:32s} {info['rows']:>7,d}  {info['sha256'][:12]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
