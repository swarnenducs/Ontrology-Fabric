#!/usr/bin/env python3
"""Compare the ontology's documented columns with the live Gold catalog (Phase 14).

* ``APP_ENV=azure``: reads ``INFORMATION_SCHEMA.COLUMNS`` through the MCP Gold engine.
* ``APP_ENV=local``: compares against the SQLite mirror (``PRAGMA table_info``).

Never auto-updates the ontology — prints a report and exits 1 when documented columns are missing.
Run from the repo (uses ``mcp_server/`` on ``sys.path``):

    python scripts/check_fabric_drift.py
"""
from __future__ import annotations

import argparse
import sqlite3
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

ROOT = Path(__file__).resolve().parents[1]
MCP = ROOT / "mcp_server"
if str(MCP) not in sys.path:
    sys.path.insert(0, str(MCP))


@dataclass(frozen=True)
class Finding:
    kind: str  # missing_in_db | extra_in_db | type_mismatch
    object: str
    column: str
    detail: str


def _split(obj: str) -> tuple[str, str]:
    if "." in obj:
        schema, name = obj.split(".", 1)
        return schema, name
    return "dbo", obj


def ontology_columns(onto) -> dict[str, dict[str, str]]:
    """object -> {column -> type} for tables (typed attributes) and documented views."""
    out: dict[str, dict[str, str]] = {}
    for entity in onto.entities.values():
        cols = {a.column: a.type for a in entity.attributes if a.column}
        if cols:
            out[entity.table_name] = cols
    for name, entry in onto.view_columns.views.items():
        out[name] = {c.name: c.type for c in entry.columns}
    return out


def sqlite_catalog(db_path: Path, objects: Iterable[str]) -> dict[str, dict[str, str]]:
    catalog: dict[str, dict[str, str]] = {}
    uri = db_path.resolve().as_uri() + "?mode=ro"
    with sqlite3.connect(uri, uri=True) as conn:
        present = {r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type IN ('table','view')")}
        for obj in objects:
            _, name = _split(obj)
            if name not in present:
                continue
            rows = conn.execute(f'PRAGMA table_info("{name}")').fetchall()
            catalog[obj] = {r[1]: (r[2] or "TEXT") for r in rows}
    return catalog


def fabric_catalog(settings, objects: Iterable[str]) -> dict[str, dict[str, str]]:
    from sqlalchemy import text

    from fabric_mcp.sql.engine import gold_engine

    catalog: dict[str, dict[str, str]] = {}
    engine = gold_engine(settings)
    with engine.connect() as conn:
        for obj in objects:
            schema, name = _split(obj)
            rows = conn.execute(text(
                "SELECT COLUMN_NAME, DATA_TYPE FROM INFORMATION_SCHEMA.COLUMNS "
                "WHERE TABLE_SCHEMA = :schema AND TABLE_NAME = :name"
            ), {"schema": schema, "name": name}).fetchall()
            if rows:
                catalog[obj] = {r[0]: r[1] for r in rows}
    return catalog


def compare(expected: dict[str, dict[str, str]], actual: dict[str, dict[str, str]],
            *, check_types: bool = False) -> list[Finding]:
    findings: list[Finding] = []
    for obj, cols in sorted(expected.items()):
        live = actual.get(obj)
        if live is None:
            for col in cols:
                findings.append(Finding("missing_in_db", obj, col, "object not found in catalog"))
            continue
        for col, typ in cols.items():
            if col not in live:
                findings.append(Finding("missing_in_db", obj, col, "column documented in ontology, absent in DB"))
            elif check_types and live[col] and typ and live[col].split("(")[0].lower() != typ.split("(")[0].lower():
                findings.append(Finding("type_mismatch", obj, col, f"ontology={typ} db={live[col]}"))
        for col in live:
            if col not in cols:
                findings.append(Finding("extra_in_db", obj, col, "present in DB, not typed in ontology"))
    return findings


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Compare ontology columns with the Gold catalog")
    parser.add_argument("--check-types", action="store_true",
                        help="Also flag type name mismatches (often noisy across SQLite vs T-SQL)")
    parser.add_argument("--objects", nargs="*", help="Limit to these schema-qualified objects")
    args = parser.parse_args(argv)

    from fabric_mcp.config import get_settings
    from fabric_mcp.ontology.loader import get_ontology

    settings = get_settings()
    onto = get_ontology(settings)
    expected = ontology_columns(onto)
    if args.objects:
        wanted = set(args.objects)
        expected = {k: v for k, v in expected.items() if k in wanted}

    if settings.is_local:
        db = settings.resolve(settings.GOLD_DB_PATH)
        if not db.is_file():
            print(f"local Gold mirror missing: {db}", file=sys.stderr)
            return 2
        actual = sqlite_catalog(db, expected.keys())
        source = f"sqlite:{db}"
    else:
        actual = fabric_catalog(settings, expected.keys())
        source = f"fabric:{settings.FABRIC_SQL_ENDPOINT}/{settings.FABRIC_DATABASE}"

    findings = compare(expected, actual, check_types=args.check_types)
    errors = [f for f in findings if f.kind != "extra_in_db"]
    extras = [f for f in findings if f.kind == "extra_in_db"]

    print(f"Fabric drift check against {source}")
    print(f"Ontology objects compared: {len(expected)}")
    print(f"Findings: {len(errors)} error(s), {len(extras)} extra column(s) in DB")
    for f in errors:
        print(f"  ERROR  [{f.kind}] {f.object}.{f.column}: {f.detail}")
    for f in extras[:50]:
        print(f"  INFO   [{f.kind}] {f.object}.{f.column}: {f.detail}")
    if len(extras) > 50:
        print(f"  … {len(extras) - 50} more extras omitted")
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
