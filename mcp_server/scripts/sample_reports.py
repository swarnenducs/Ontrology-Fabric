"""Build a sample PPTX and PDF through the MCP tools from two queries on the local mirror (Phase 8 exit check).

Runs the server in process (no network), calls execute_readonly_sql for an agreement-price query and a
monthly-revenue query, then generate_ppt_report and generate_pdf_report, and writes both files to --out.

Usage:
    python scripts/sample_reports.py --out <folder>
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from fastmcp import Client  # noqa: E402

from fabric_mcp.config import Settings  # noqa: E402
from fabric_mcp.ontology.loader import get_ontology  # noqa: E402
from fabric_mcp.ontology.retriever import Retriever  # noqa: E402
from fabric_mcp.server import create_server  # noqa: E402

PRICES = ("SELECT i.AGREEMENT_NUM, i.AGREEMENT_PROD_NUM, i.AGREEMENT_DERIVED_EA_AMOUNT "
          "FROM dbo.fact_agreement_item AS i "
          "WHERE i.CONDITION_TYPE = 'ZBPR' AND i.AGREEMENT_NUM = '0000012345' AND ISNULL(i.AGREEMENT_DEL_IND, '') <> 'X' "
          "ORDER BY i.AGREEMENT_PROD_NUM")
MONTHLY = ("WITH anchor AS (SELECT MAX(c0.CLAIM_PRICING_DT) AS max_dt FROM dbo.fact_claims AS c0) "
           "SELECT DATEFROMPARTS(YEAR(c.CLAIM_PRICING_DT), MONTH(c.CLAIM_PRICING_DT), 1) AS month_start, "
           "SUM(c.CLAIM_SUB_TOTAL_2) AS revenue, COUNT(*) AS claim_lines "
           "FROM dbo.fact_claims AS c CROSS JOIN anchor AS a "
           "WHERE c.CLAIM_POSTING_STATUS = '2' AND ISNULL(c.CLAIM_CATEGORY, '') <> 'C' "
           "AND c.CLAIM_PRICING_DT > DATEADD(MONTH, -12, a.max_dt) AND c.CLAIM_PRICING_DT <= a.max_dt "
           "GROUP BY DATEFROMPARTS(YEAR(c.CLAIM_PRICING_DT), MONTH(c.CLAIM_PRICING_DT), 1) "
           "ORDER BY month_start")


async def build(out: Path) -> list[Path]:
    settings = Settings(_env_file=None, APP_ENV="local")
    onto = get_ontology(settings)
    server = create_server(settings, onto=onto, retriever=Retriever(onto))
    async with Client(server) as c:
        prices = (await c.call_tool("execute_readonly_sql", {"sql": PRICES})).structured_content
        monthly = (await c.call_tool("execute_readonly_sql", {"sql": MONTHLY})).structured_content
        for name, r in (("prices", prices), ("monthly", monthly)):
            if r["status"] != "ok":
                raise SystemExit(f"{name} query failed: {r['status']} {r.get('errors') or r.get('error')}")
        spec = {
            "title": "Agreement prices and claim revenue",
            "subtitle": "Sample report from the local mirror",
            "sections": [
                {"heading": "Highlights", "kind": "bullets", "bullets": [
                    f"Agreement 0000012345 prices {prices['row_count']} products (agreement price, ZBPR).",
                    f"Revenue over the last 12 months of data, by month ({monthly['row_count']} months).",
                    "All figures come from synthetic data; see Definitions & Method."]},
                {"heading": "Agreement price per product", "kind": "chart", "request_id": "r-1",
                 "chart": {"type": "bar", "x": "AGREEMENT_PROD_NUM", "y": ["AGREEMENT_DERIVED_EA_AMOUNT"]}},
                {"heading": "Agreement prices", "kind": "table", "request_id": "r-1"},
                {"heading": "Monthly revenue", "kind": "chart", "request_id": "r-2",
                 "chart": {"type": "line", "x": "month_start", "y": ["revenue"]}},
                {"heading": "Monthly revenue and claim lines", "kind": "table", "request_id": "r-2"},
                {"heading": "Reading the numbers", "kind": "text",
                 "text": "Prices are per each (EA). Revenue is CLAIM_SUB_TOTAL_2 over posted, non-category-C claims."},
            ],
            "definitions_and_method": [
                {"request_id": "r-1", "question": "What is the agreement price for each product on agreement 0000012345?",
                 "objects": prices["objects"], "formulas": ["fact_agreement_item.AGREEMENT_DERIVED_EA_AMOUNT"],
                 "filters": ["CONDITION_TYPE = 'ZBPR'", "ISNULL(AGREEMENT_DEL_IND, '') <> 'X'"],
                 "as_of": prices["data_through"], "data_mode": prices["data_mode"]},
                {"request_id": "r-2", "question": "What was revenue by month over the last 12 months?",
                 "objects": monthly["objects"], "formulas": ["SUM(fact_claims.CLAIM_SUB_TOTAL_2)"],
                 "filters": ["CLAIM_POSTING_STATUS = '2'", "ISNULL(CLAIM_CATEGORY, '') <> 'C'",
                             "last 12 months up to MAX(CLAIM_PRICING_DT)"],
                 "as_of": monthly["data_through"], "data_mode": monthly["data_mode"]},
            ],
        }
        results = [{"request_id": "r-1", "columns": prices["columns"], "rows": prices["rows"]},
                   {"request_id": "r-2", "columns": monthly["columns"], "rows": monthly["rows"]}]
        out.mkdir(parents=True, exist_ok=True)
        written = []
        for tool in ("generate_ppt_report", "generate_pdf_report"):
            f = (await c.call_tool(tool, {"spec": spec, "results": results})).structured_content
            path = out / f["file_name"]
            path.write_bytes(base64.b64decode(f["content_base64"]))
            print(f"wrote {path} ({f['pages']} pages, {f['size_bytes']:,} bytes)")
            written.append(path)
    return written


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, required=True)
    asyncio.run(build(parser.parse_args(argv).out))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
