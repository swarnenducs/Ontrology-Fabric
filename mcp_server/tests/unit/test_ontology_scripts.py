"""scripts/extract_ontology_yaml.py and scripts/extract_workbook_overlays.py."""
from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from scripts import extract_ontology_yaml, extract_workbook_overlays
from fabric_mcp.ontology.models import ProcedureSignaturesOverlay, ViewColumnsOverlay

pytestmark = [pytest.mark.env_local, pytest.mark.gate_pr]


def test_extract_requires_exactly_one_yaml_block(tmp_path: Path) -> None:
    md = tmp_path / "o.md"
    md.write_text("# x\n```yaml\na: 1\n```\n\n```yaml\nb: 2\n```\n", encoding="utf-8")
    with pytest.raises(ValueError, match="exactly one"):
        extract_ontology_yaml.extract(md)


def test_extract_copies_block_verbatim_and_check_detects_staleness(tmp_path: Path) -> None:
    md, out = tmp_path / "o.md", tmp_path / "o.yml"
    md.write_text("intro\n```yaml\nontology:\n  name: X  # comment kept\n```\nend\n", encoding="utf-8")
    assert extract_ontology_yaml.main(["--source", str(md), "--out", str(out), "--check"]) == 1  # missing
    assert extract_ontology_yaml.main(["--source", str(md), "--out", str(out)]) == 0
    assert out.read_text(encoding="utf-8").endswith("ontology:\n  name: X  # comment kept\n")
    assert extract_ontology_yaml.main(["--source", str(md), "--out", str(out), "--check"]) == 0
    md.write_text("```yaml\nontology:\n  name: Y\n```\n", encoding="utf-8")
    assert extract_ontology_yaml.main(["--source", str(md), "--out", str(out), "--check"]) == 1


def test_repo_yaml_is_up_to_date() -> None:
    assert extract_ontology_yaml.main(["--check"]) == 0


def test_workbook_absent_writes_empty_overlays(tmp_path: Path) -> None:
    args = ["--workbook", str(tmp_path / "missing.xlsx"), "--overlays", str(tmp_path / "ov")]
    assert extract_workbook_overlays.main(args) == 0
    views = ViewColumnsOverlay.model_validate(yaml.safe_load((tmp_path / "ov" / "view_columns.yml").read_text(encoding="utf-8")))
    procs = ProcedureSignaturesOverlay.model_validate(yaml.safe_load((tmp_path / "ov" / "procedure_signatures.yml").read_text(encoding="utf-8")))
    assert views.views == {} and procs.procedures == {}


def test_workbook_absent_keeps_existing_overlays_unless_forced(tmp_path: Path) -> None:
    ov = tmp_path / "ov"
    ov.mkdir()
    (ov / "view_columns.yml").write_text("views: {}\n# keep me\n", encoding="utf-8")
    args = ["--workbook", str(tmp_path / "missing.xlsx"), "--overlays", str(ov)]
    extract_workbook_overlays.main(args)
    assert "keep me" in (ov / "view_columns.yml").read_text(encoding="utf-8")
    extract_workbook_overlays.main([*args, "--force"])
    assert "keep me" not in (ov / "view_columns.yml").read_text(encoding="utf-8")


def test_workbook_present_does_not_guess_a_layout(tmp_path: Path) -> None:
    from openpyxl import Workbook

    wb = Workbook()
    wb.active.title = "GoldLayerTables"
    wb.active.append(["Object", "Column", "Type"])
    path = tmp_path / "wb.xlsx"
    wb.save(path)
    ov = tmp_path / "ov"
    assert extract_workbook_overlays.main(["--workbook", str(path), "--overlays", str(ov)]) == 2
    assert not ov.exists()  # nothing written
