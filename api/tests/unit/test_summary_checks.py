"""Summary accuracy checks (validation_plan.md SUM-30 – SUM-33) and the summary labels of the history list."""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from nl2sql_api.prompts.models import SessionSummaryOutput
from nl2sql_api.services.context_service import invented_numbers, invented_objects, verbatim_rows
from nl2sql_api.services.history_service import summary_label

pytestmark = [pytest.mark.env_local, pytest.mark.gate_pr]

SOURCE = ("Agreement 0000012345 prices 19 products; the highest is 356.63 per each. Revenue was 1,234,567.891 "
          "through 2026-10-19 (12.5% of the total).")


def test_sum30_every_section_is_required() -> None:
    full = {"summary_text": "s", "questions": [], "objects_used": [], "metrics": [], "key_findings": [], "files": [],
            "not_documented_requests": [], "clarifications": []}
    SessionSummaryOutput.model_validate(full)
    for key in full:
        with pytest.raises(ValidationError):
            SessionSummaryOutput.model_validate({k: v for k, v in full.items() if k != key})


@pytest.mark.parametrize("text", [
    "19 products were priced on agreement 0000012345.",
    "Revenue was 1,234,567.89 through 2026-10-19.",  # rounded to 2 dp
    "Revenue was 1234567.891.",  # without separators
    "The top price was 356.63, about 12.5% of the total.",
    "The user asked three questions over 2 turns.",  # small counts are not data
])
def test_sum31_known_numbers_pass(text: str) -> None:
    assert invented_numbers(text, SOURCE) == []


@pytest.mark.parametrize("text, bad", [
    ("Revenue was 2,000,000.", "2,000,000"),
    ("The highest price is 356.64.", "356.64"),
    ("Data runs through 2026-11-30.", "2026-11-30"),
    ("Margins grew 14%.", "14"),
])
def test_sum31_invented_numbers_are_found(text: str, bad: str) -> None:
    assert bad in invented_numbers(text, SOURCE)


def test_sum32_objects_must_have_been_used() -> None:
    used = {"fact_agreement_item", "dim_product"}
    assert invented_objects("Prices come from dbo.fact_agreement_item joined to dim_product.", used) == []
    assert invented_objects("Also checked dbo.vw_base6_price and usp_CPQ_Prompt_X.", used) == [
        "usp_CPQ_Prompt_X", "vw_base6_price"]


def test_sum33_counts_consecutive_verbatim_rows() -> None:
    rows = [[f"p{i}", 10 + i] for i in range(8)]
    text = " ".join(f"p{i} {10 + i}" for i in range(6))
    assert verbatim_rows(text, rows) == 6
    assert verbatim_rows("p0 10, p1 11, p5 15", rows) == 2
    assert verbatim_rows("nothing here", rows) == 0


def _summary(status: str, covered: str | None, text: str | None = "final text"):
    return SimpleNamespace(status=status, covered_through_request_id=covered, summary_text=text)


@pytest.mark.parametrize("turns, latest, summary, snapshot, label", [
    (0, None, None, None, "none"),
    (2, "r2", _summary("done", "r2"), None, "final"),
    (3, "r3", _summary("done", "r2"), None, "provisional"),  # the session continued after its summary
    (2, "r2", _summary("pending", None, None), None, "pending"),
    (2, "r2", _summary("failed", None, None), None, "pending"),
    (5, "r5", None, SimpleNamespace(summary_text="Earlier: ..."), "provisional"),
])
def test_summary_labels(turns, latest, summary, snapshot, label) -> None:
    assert summary_label(turns, latest, summary, snapshot)[0] == label
