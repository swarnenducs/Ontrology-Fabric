"""Fill ontology/overlays/view_columns.yml and procedure_signatures.yml from the workbook.

Workbook: ontology/source/Fabric_Tables_Definition.xlsx (git-ignored, confidential).

* Workbook ABSENT (the current state): writes empty overlays, so every curated view falls back to base
  tables and every procedure is NOT_DOCUMENTED for execution (docs/IMPLEMENTATION_NOTES.md C14).
  Existing overlay files are left alone unless --force is given.
* Workbook PRESENT: the workbook's layout has not been seen yet, so no parser is guessed. The script lists
  the sheets and their header rows and exits with status 2. The parser is written against the real
  layout once the workbook is supplied (evidence policy: never invent columns or signatures).

Usage:
    python scripts/extract_workbook_overlays.py [--force]
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
WORKBOOK = PROJECT_ROOT / "ontology" / "source" / "Fabric_Tables_Definition.xlsx"
OVERLAYS = PROJECT_ROOT / "ontology" / "overlays"

_EMPTY = {
    "view_columns.yml": (
        "# Output columns per curated view, read from the workbook (plan.md §4.1).\n"
        "# EMPTY: Fabric_Tables_Definition.xlsx was not supplied, so no view columns are documented and\n"
        "# every curated view falls back to base tables (waiver OI-02).\n"
        "#\n"
        "# Entry format (only views listed in the ontology's curated_views are accepted):\n"
        "#   views:\n"
        "#     dbo.vw_example:\n"
        "#       evidence: \"<sheet>!<cell range>\"\n"
        "#       columns:\n"
        "#         - {name: COLUMN_NAME, type: varchar(10)}\n"
        "source: null\n"
        "views: {}\n"
    ),
    "procedure_signatures.yml": (
        "# Parameters and result sets per stored procedure, read from the workbook (plan.md §4.1).\n"
        "# EMPTY: Fabric_Tables_Definition.xlsx was not supplied, so every procedure is NOT_DOCUMENTED\n"
        "# for execution (waiver OI-03).\n"
        "#\n"
        "# Entry format (only procedures listed in the ontology's stored_procedures are accepted):\n"
        "#   procedures:\n"
        "#     dbo.usp_example:\n"
        "#       evidence: \"<sheet>!<cell range>\"\n"
        "#       parameters:\n"
        "#         - {name: AGREEMENT_NUM, type: varchar(10), direction: in}\n"
        "#       result_sets:\n"
        "#         - [{name: COLUMN_NAME, type: decimal(18,6)}]\n"
        "source: null\n"
        "procedures: {}\n"
    ),
}


def describe_workbook(path: Path) -> list[str]:
    from openpyxl import load_workbook

    wb = load_workbook(path, read_only=True, data_only=True)
    lines = []
    try:
        for ws in wb.worksheets:
            header = next(ws.iter_rows(min_row=1, max_row=1, values_only=True), ())
            cols = [str(c) for c in header if c is not None]
            lines.append(f"  sheet {ws.title!r}: {ws.max_row} rows; header: {cols}")
    finally:
        wb.close()
    return lines


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--workbook", type=Path, default=WORKBOOK)
    parser.add_argument("--overlays", type=Path, default=OVERLAYS)
    parser.add_argument("--force", action="store_true", help="overwrite existing overlay files with empty ones")
    args = parser.parse_args(argv)

    if args.workbook.exists():
        print(f"Workbook found: {args.workbook}")
        print("\n".join(describe_workbook(args.workbook)))
        print("No parser exists for this workbook layout yet. Share the layout above so the parser can be "
              "written against it; overlays were not changed.", file=sys.stderr)
        return 2

    print(f"Workbook absent ({args.workbook}): overlays stay empty; views fall back to base tables, "
          "procedures are NOT_DOCUMENTED for execution.")
    args.overlays.mkdir(parents=True, exist_ok=True)
    for name, content in _EMPTY.items():
        target = args.overlays / name
        if target.exists() and not args.force:
            print(f"  kept     {target.name} (exists; use --force to reset)")
            continue
        target.write_text(content, encoding="utf-8", newline="\n")
        print(f"  wrote    {target.name} (empty)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
