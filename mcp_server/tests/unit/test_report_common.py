"""Report plan checks: chart column resolution for planner display names."""
from __future__ import annotations

import pytest

from fabric_mcp.reports.common import ReportInputError, check_plan, resolve_column
from fabric_mcp.tools.models import ReportDocumentSpec, ReportResult


COLS = ["AGREEMENT_NUM", "AGREEMENT_PROD_NUM", "AGREEMENT_DERIVED_EA_AMOUNT"]


@pytest.mark.parametrize("label, expected", [
    ("AGREEMENT_PROD_NUM", "AGREEMENT_PROD_NUM"),
    ("agreement_prod_num", "AGREEMENT_PROD_NUM"),
    ("Product Number", "AGREEMENT_PROD_NUM"),
    ("Agreement Derived EA Amount", "AGREEMENT_DERIVED_EA_AMOUNT"),
    ("NOPE", None),
    ("Price", None),
])
def test_resolve_column(label: str, expected: str | None) -> None:
    assert resolve_column(label, COLS) == expected


def test_check_plan_rewrites_display_chart_columns() -> None:
    spec = ReportDocumentSpec.model_validate({
        "title": "T",
        "sections": [{
            "heading": "Agreement Prices Chart", "kind": "chart", "request_id": "fc8c",
            "chart": {"type": "bar", "x": "Product Number", "y": ["Agreement Derived EA Amount"]},
        }],
        "definitions_and_method": [{
            "request_id": "fc8c", "question": "prices", "objects": [], "formulas": [], "filters": [],
        }],
    })
    results = [ReportResult.model_validate({
        "request_id": "fc8c", "columns": COLS,
        "rows": [["A", "P1", 1.5], ["A", "P2", 2.0]],
    })]
    by_id = check_plan(spec, results)
    assert "fc8c" in by_id
    chart = spec.sections[0].chart
    assert chart is not None
    assert chart.x == "AGREEMENT_PROD_NUM"
    assert chart.y == ["AGREEMENT_DERIVED_EA_AMOUNT"]


def test_check_plan_still_rejects_unknown_column() -> None:
    spec = ReportDocumentSpec.model_validate({
        "title": "T",
        "sections": [{
            "heading": "Chart", "kind": "chart", "request_id": "r1",
            "chart": {"type": "bar", "x": "NOPE", "y": ["AGREEMENT_DERIVED_EA_AMOUNT"]},
        }],
        "definitions_and_method": [{
            "request_id": "r1", "question": "q", "objects": [], "formulas": [], "filters": [],
        }],
    })
    results = [ReportResult.model_validate({
        "request_id": "r1", "columns": COLS, "rows": [["A", "P1", 1.0]],
    })]
    with pytest.raises(ReportInputError, match="NOPE"):
        check_plan(spec, results)
