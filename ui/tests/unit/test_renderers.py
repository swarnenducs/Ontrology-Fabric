"""Block renderers (§5.6) — display ``d``, escape injection, unknown-type fallback."""
from __future__ import annotations

import pytest

from nl2sql_ui.renderers import envelope_from_event, render_blocks, render_unknown

pytestmark = [pytest.mark.env_local, pytest.mark.gate_pr]


def test_scalar_and_record_and_list() -> None:
    md = render_blocks([
        {"type": "scalar", "label": "Agreements", "value": {"v": 1284, "d": "1,284"}, "as_of": "2026-10-18"},
        {"type": "record", "title": "Fees", "fields": [
            {"label": "Rebate %", "value": {"v": "0.153", "d": "15.3%"}}]},
        {"type": "list", "label": "Products", "items": [{"v": "0000012345", "d": "0000012345"}],
         "total_items": 1},
    ])
    assert "1,284" in md and "Agreements" in md and "15.3%" in md and "0000012345" in md


def test_large_table_shows_inline_with_a_footer() -> None:
    md = render_blocks([{
        "type": "table", "title": "Revenue", "columns": [{"label": "A"}, {"label": "B"}],
        "rows": [[{"d": "1"}, {"d": "2"}]], "total_rows": 214, "truncated": True,
    }])
    assert "| A | B |" in md and "| 1 | 2 |" in md  # the table sits under the answer text
    assert "Showing 1 of 214 rows</span>" in md  # short footer: the API's own notice offers the Excel file


def test_escaping_blocks_script_and_pipes() -> None:
    md = render_blocks([{
        "type": "table", "columns": [{"label": "note"}],
        "rows": [[{"v": "<script>x</script>", "d": "<script>x</script>|boom"}]],
        "total_rows": 1,
    }])
    assert "<script>" not in md or "&lt;script&gt;" in md
    assert "\\|boom" in md or "\\|boom" in md.replace("\\\\", "\\")


def test_unknown_type_fallback() -> None:
    md = render_unknown({"type": "heatmap", "x": 1})
    assert "Unrecognised response type" in md and "heatmap" in md


def test_mixed_unknown_does_not_break_siblings() -> None:
    md = render_blocks([
        {"type": "text", "markdown": "Hello"},
        {"type": "heatmap", "x": 1},
        {"type": "notice", "level": "info", "title": "Note", "message": "ok"},
    ])
    assert "Hello" in md and "Unrecognised" in md and "Note" in md


def test_envelope_prefers_payload_and_maps_legacy() -> None:
    typed = envelope_from_event("answer", {
        "payload": {"payload_version": "1.0", "status": "answer", "request_id": "r",
                    "blocks": [{"type": "text", "markdown": "Hi"}]},
        "answer": "ignored",
    })
    assert typed["blocks"][0]["markdown"] == "Hi"
    legacy = envelope_from_event("not_documented", {"message": "NOT_DOCUMENTED: churn"})
    assert legacy["blocks"][0]["type"] == "notice"
    assert "churn" in legacy["blocks"][0]["message"]


def test_full_results_file_is_an_excel_chip() -> None:
    md = render_blocks([{"type": "file", "file_id": "r1", "format": "xlsx", "file_name": "results-r1.xlsx",
                         "source": "result", "request_id": "r1", "row_count": 250,
                         "download_url": "/v1/sessions/s/results/r1/download?format=xlsx"}])
    assert "Excel file: results-r1.xlsx (250 rows)" in md and "Downloads" in md and "/v1/" not in md


def test_more_rows_offer_reads_as_a_plain_question() -> None:
    md = render_blocks([{"type": "notice", "level": "info", "code": "MORE_ROWS", "title": "More rows available",
                         "message": "This result has 250 rows and the chat shows the first 10. "
                                    "Would you like all 250 rows in Excel?"}])
    assert md.endswith("Would you like all 250 rows in Excel?") and "notice-info" in md
