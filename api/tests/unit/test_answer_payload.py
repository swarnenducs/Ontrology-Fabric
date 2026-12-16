"""Typed answer payload builder (§5.6)."""
from __future__ import annotations

import zipfile

import pytest

from nl2sql_api.graph.answer_payload import (
    blocks_from_result,
    clarification_block,
    make_payload,
    notice_block,
    plain_text_from_blocks,
    result_to_csv,
    result_to_xlsx,
    value_cell,
)

pytestmark = [pytest.mark.env_local, pytest.mark.gate_pr]


def test_identifier_keeps_leading_zeros() -> None:
    cell = value_cell("0000012345", value_type="string", semantic_type="identifier")
    assert cell == {"v": "0000012345", "d": "0000012345"}


def test_decimal_stays_string_in_v() -> None:
    cell = value_cell("184233.410000", value_type="decimal", semantic_type="currency", currency="USD")
    assert isinstance(cell["v"], str) and cell["v"].startswith("184233")
    assert "184" in cell["d"] and "USD" in cell["d"]


def test_percent_uses_display_from_ratio() -> None:
    cell = value_cell("0.153", value_type="decimal", semantic_type="percent", scale="ratio")
    assert cell["d"].endswith("%") and "15.3" in cell["d"]


def test_null_is_em_dash() -> None:
    assert value_cell(None)["d"] == "—"


def test_scalar_shape() -> None:
    blocks = blocks_from_result(columns=["n"], rows=[[1284]], row_count=1, text="Count of agreements.")
    assert blocks[0]["type"] == "text"
    assert blocks[1]["type"] == "scalar"
    assert blocks[1]["value"]["d"] == "1,284"


def test_record_shape() -> None:
    blocks = blocks_from_result(
        columns=["rebate_pct", "admin_fee_pct"], rows=[[0.153, 0.025]], row_count=1)
    assert blocks[0]["type"] == "record" and len(blocks[0]["fields"]) == 2
    assert blocks[0]["fields"][0]["semantic_type"] == "percent"


def test_list_shape_and_cap() -> None:
    rows = [[f"PROD-{i:04d}"] for i in range(60)]
    blocks = blocks_from_result(columns=["PROD_NUM"], rows=rows, row_count=60)
    assert blocks[0]["type"] == "list" and len(blocks[0]["items"]) == 50
    assert blocks[0]["truncated"] is True


def test_large_table_preview_and_urls() -> None:
    cols = [f"c{i}" for i in range(3)]
    rows = [[i, i + 1, i + 2] for i in range(80)]
    blocks = blocks_from_result(columns=cols, rows=rows, row_count=80, truncated=False,
                                session_id="sess1", request_id="req1")
    table = next(b for b in blocks if b["type"] == "table")
    # a short preview sits under the answer; the rest is offered as an Excel file
    assert table["row_count_shown"] == 10 and table["total_rows"] == 80
    assert table["download_urls"]["csv"].endswith("/download?format=csv")
    assert table["next_page_url"] and "page=2" in table["next_page_url"]
    (offer,) = [b for b in blocks if b["type"] == "notice" and b.get("code") == "MORE_ROWS"]
    assert offer["message"] == ("This result has 80 rows and the chat shows the first 10. "
                                "Would you like all 80 rows in Excel?")


def test_script_injection_survives_as_text_in_plain() -> None:
    blocks = blocks_from_result(columns=["note"], rows=[["<script>alert(1)</script>"]], row_count=1)
    text = plain_text_from_blocks(blocks)
    assert "<script>" in text  # escaping is a UI concern; API keeps raw v/d


def test_unknown_block_in_plain_text() -> None:
    assert "Unrecognised" in plain_text_from_blocks([{"type": "heatmap", "x": 1}])


def test_clarification_and_notice_payload() -> None:
    p = make_payload(status="clarification", request_id="r1",
                     blocks=[clarification_block("Which price?", ["Agreement", "List"])])
    assert p["payload_version"] == "1.0" and p["blocks"][0]["options"] == ["Agreement", "List"]
    n = notice_block("warning", "NOT_DOCUMENTED", "Not documented", "missing metric")
    assert n["level"] == "warning"


def test_csv_and_xlsx_roundtrip() -> None:
    cols = ["AGREEMENT_NUM", "revenue"]
    rows = [["0000012345", "184233.410000"], [None, 1]]
    csv_bytes = result_to_csv(cols, rows)
    assert b"0000012345" in csv_bytes and csv_bytes.startswith(b"\xef\xbb\xbf")
    xlsx = result_to_xlsx(cols, rows)
    with zipfile.ZipFile(__import__("io").BytesIO(xlsx)) as zf:
        assert "xl/worksheets/sheet1.xml" in zf.namelist()
        sheet = zf.read("xl/worksheets/sheet1.xml").decode()
        assert "0000012345" in sheet


def test_email_keeps_bullet_lines_together() -> None:
    from nl2sql_api.graph.nodes import email_text

    text = email_text({"greeting": "Hi team,", "body": ["Prices are below.", "- Lowest: 4.82", "- Highest: 445.61",
                                                        "Let me know."], "closing": "Thanks.", "subject": "s"})
    assert "Prices are below.\n\n- Lowest: 4.82\n- Highest: 445.61\n\nLet me know." in text
