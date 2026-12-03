"""NL-07 — Ontology integrity checks (plan.md §4.2) pass on the real ontology, with only the known §13
issues waived in ontology/waivers.yml (validation_plan.md, gate PR)."""
from __future__ import annotations

import pytest

from fabric_mcp.ontology.loader import load_ontology
from tests.support.ontology_files import REAL_ONTOLOGY, REAL_OVERLAYS, REAL_WAIVERS

pytestmark = [pytest.mark.env_local, pytest.mark.gate_pr]

# Every waiver id must trace to a documented ontology issue (docs/IMPLEMENTATION_NOTES.md §3).
DOCUMENTED_ISSUES = {"OI-01", "OI-02", "OI-03", "OI-04", "OI-05", "OI-06", "OI-07", "OI-17", "OI-18", "OI-19"}


def test_nl07_integrity_passes_with_documented_waivers_only() -> None:
    onto = load_ontology(REAL_ONTOLOGY, REAL_OVERLAYS, REAL_WAIVERS, enforce=False)
    report = onto.integrity
    assert report.unwaived == (), report.summary()
    assert report.stale_waivers == (), report.summary()
    assert {waiver_id for _, waiver_id in report.waived} <= DOCUMENTED_ISSUES


def test_nl07_documented_joins_are_fully_grounded() -> None:
    """§4.2 #1 and #4 have no waivers at all: every join column exists and no names collide."""
    onto = load_ontology(REAL_ONTOLOGY, REAL_OVERLAYS, REAL_WAIVERS)
    assert not [f for f in onto.integrity.findings if f.check == "join_columns"]
    assert not [f for f in onto.integrity.findings if f.code == "case_collision"]


def test_nl07_ontology_yaml_matches_its_markdown_source() -> None:
    from scripts.extract_ontology_yaml import DEFAULT_SOURCE, extract

    assert REAL_ONTOLOGY.read_text(encoding="utf-8").replace("\r\n", "\n") == extract(DEFAULT_SOURCE)
