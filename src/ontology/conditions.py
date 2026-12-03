"""Parse the ontology's join/filter condition strings into column predicates.

The ontology writes conditions in three notations (OI-11):
  * relationships:          ``dbo.fact_claims.CLAIM_PROD_NUM = dbo.dim_product.PROD_NUM``
  * canonical join paths:   ``AgreementItem.CUSTOMER_NUM = Membership.TRADE_ORG`` / ``Customer.IS_CURRENT = 'Y'``
  * implied-entity filters: ``CONDITION_TYPE = 'ZBPR'`` (entity given by context)

A condition is one or more ``=`` predicates joined by ``AND``. Documented trailing prose after the last
predicate (e.g. "... for trade-organization enrichment", "... when documented by the selected view") is
kept as ``annotation`` and never treated as SQL (OI-09, OI-10). Anything else fails to parse.

Only equality is supported because only equality occurs in the documented joins and filters.
"""
from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass

_IDENT = r"[A-Za-z_][A-Za-z0-9_]*"
_REF = rf"(?:{_IDENT}\.){{0,2}}{_IDENT}"
_PREDICATE = re.compile(
    rf"^\s*(?P<left>{_REF})\s*=\s*(?P<right>{_REF}|'[^']*')(?:\s+(?P<tail>\S.*?))?\s*$",
    re.S,
)
_AND = re.compile(r"\s+AND\s+")  # upper-case AND only: lower-case "and" belongs to prose annotations


class ConditionParseError(ValueError):
    """The text is not a sequence of documented equality predicates."""


@dataclass(frozen=True, slots=True)
class ColumnRef:
    qualifier: str | None  # as written: 'dbo.dim_product', 'Product', or None
    entity: str | None  # resolved entity name; None when the qualifier is unknown
    column: str

    def __str__(self) -> str:
        return f"{self.entity or self.qualifier or '?'}.{self.column}"


@dataclass(frozen=True, slots=True)
class ColumnEq:
    left: ColumnRef
    right: ColumnRef


@dataclass(frozen=True, slots=True)
class LiteralEq:
    column: ColumnRef
    value: str


Predicate = ColumnEq | LiteralEq


@dataclass(frozen=True, slots=True)
class ParsedCondition:
    text: str
    predicates: tuple[Predicate, ...]
    annotation: str | None = None

    @property
    def joins(self) -> tuple[ColumnEq, ...]:
        return tuple(p for p in self.predicates if isinstance(p, ColumnEq))

    @property
    def filters(self) -> tuple[LiteralEq, ...]:
        return tuple(p for p in self.predicates if isinstance(p, LiteralEq))

    @property
    def refs(self) -> tuple[ColumnRef, ...]:
        out: list[ColumnRef] = []
        for p in self.predicates:
            out += [p.left, p.right] if isinstance(p, ColumnEq) else [p.column]
        return tuple(out)


EntityResolver = Callable[[str], str | None]


def _ref(text: str, resolve: EntityResolver, default_entity: str | None) -> ColumnRef:
    parts = text.split(".")
    column = parts[-1]
    qualifier = ".".join(parts[:-1]) or None
    if qualifier is None:
        if default_entity is None:
            raise ConditionParseError(f"unqualified column {column!r} with no implied entity")
        return ColumnRef(None, default_entity, column)
    return ColumnRef(qualifier, resolve(qualifier), column)


def parse_condition(text: str, resolve: EntityResolver, default_entity: str | None = None) -> ParsedCondition:
    """Parse ``text``. ``resolve`` maps a qualifier ('dbo.dim_x', 'dim_x' or 'Entity') to an entity name."""
    parts = _AND.split(text.strip())
    predicates: list[Predicate] = []
    annotation: str | None = None
    for i, part in enumerate(parts):
        m = _PREDICATE.match(part)
        if not m:
            raise ConditionParseError(f"not an equality predicate: {part!r}")
        if m["tail"] is not None:
            if i != len(parts) - 1:
                raise ConditionParseError(f"prose is only allowed after the last predicate: {part!r}")
            annotation = m["tail"]
        left = _ref(m["left"], resolve, default_entity)
        right_text = m["right"]
        if right_text.startswith("'"):
            predicates.append(LiteralEq(left, right_text[1:-1]))
        else:
            predicates.append(ColumnEq(left, _ref(right_text, resolve, default_entity)))
    return ParsedCondition(text=text, predicates=tuple(predicates), annotation=annotation)


def parse_column_ref(text: str, resolve: EntityResolver) -> ColumnRef:
    """Parse a single qualified column reference such as ``dbo.dim_membership.TRADE_ORG``."""
    if not re.fullmatch(_REF, text.strip()) or "." not in text:
        raise ConditionParseError(f"not a qualified column reference: {text!r}")
    return _ref(text.strip(), resolve, None)
