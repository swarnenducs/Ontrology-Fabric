"""SQLite DDL for the local Gold mirror, generated from the ontology (plan.md §5.1).

The mirror holds exactly the entity tables listed in ontology/overlays/local_mirror.yml, with their
documented attributes in document order. Key columns without a documented type are not created (C2).
Tables are created unqualified in data/gold_dbo.sqlite, which the engine attaches as schema ``dbo``,
so ``dbo.dim_customer`` resolves the same way it does in Fabric.

Type mapping (documented SQL Server type -> SQLite affinity):
  varchar(n), char(n), nvarchar(n) -> TEXT     (length is NOT enforced by SQLite; tests check it)
  date                             -> TEXT     (ISO 8601 'YYYY-MM-DD')
  int, bigint, smallint            -> INTEGER
  decimal(p,s), numeric(p,s)       -> NUMERIC
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from fabric_mcp.ontology.loader import Ontology
from fabric_mcp.ontology.models import Entity

_TYPE = re.compile(r"^\s*(?P<base>[A-Za-z]+)\s*(?:\(\s*(?P<a>\d+)\s*(?:,\s*(?P<b>\d+)\s*)?\))?\s*$")
_AFFINITY = {
    "varchar": "TEXT",
    "nvarchar": "TEXT",
    "char": "TEXT",
    "nchar": "TEXT",
    "date": "TEXT",
    "int": "INTEGER",
    "bigint": "INTEGER",
    "smallint": "INTEGER",
    "decimal": "NUMERIC",
    "numeric": "NUMERIC",
}


class UnsupportedTypeError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class ColumnType:
    documented: str  # e.g. 'varchar(10)'
    base: str  # 'varchar'
    affinity: str  # 'TEXT'
    length: int | None  # max characters for text types
    precision: int | None
    scale: int | None

    @property
    def is_text(self) -> bool:
        return self.affinity == "TEXT" and self.base != "date"

    @property
    def is_date(self) -> bool:
        return self.base == "date"


def column_type(documented: str) -> ColumnType:
    m = _TYPE.match(documented)
    if not m or m["base"].lower() not in _AFFINITY:
        raise UnsupportedTypeError(f"no SQLite mapping for documented type {documented!r}")
    base = m["base"].lower()
    a = int(m["a"]) if m["a"] else None
    b = int(m["b"]) if m["b"] else None
    text = _AFFINITY[base] == "TEXT" and base != "date"
    return ColumnType(
        documented=documented,
        base=base,
        affinity=_AFFINITY[base],
        length=a if text else None,
        precision=None if text else a,
        scale=None if text else b,
    )


def _quote(identifier: str) -> str:
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", identifier):
        raise ValueError(f"unsafe identifier: {identifier!r}")
    return f'"{identifier}"'


def table_ddl(entity: Entity) -> str:
    cols = ",\n  ".join(f"{_quote(a.column)} {column_type(a.type).affinity}" for a in entity.attributes)
    return f"CREATE TABLE {_quote(entity.object_name)} (\n  {cols}\n)"


def mirrored_entities(onto: Ontology) -> list[Entity]:
    """Entities whose tables are in the mirror, in ontology order."""
    return [e for e in onto.body.entities if e.table_name in onto.mirror_objects]


def mirror_ddl(onto: Ontology) -> list[str]:
    return [table_ddl(e) for e in mirrored_entities(onto)]
