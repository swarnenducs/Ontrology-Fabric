"""Canonical example queries for the Gradio Examples strip (``eval/example_queries.json``)."""
from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Any

from nl2sql_ui.config import PROJECT_ROOT

_EXAMPLE_QUERIES_PATH = PROJECT_ROOT.parent / "eval" / "example_queries.json"


@lru_cache(maxsize=1)
def load_example_queries() -> tuple[dict[str, Any], ...]:
    raw = json.loads(_EXAMPLE_QUERIES_PATH.read_text(encoding="utf-8"))
    if not isinstance(raw, list):
        raise ValueError(f"example_queries.json must be a list: {_EXAMPLE_QUERIES_PATH}")
    out: list[dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, dict) or "query" not in item:
            raise ValueError(f"each example needs id + query: {item!r}")
        out.append({"id": int(item["id"]), "query": str(item["query"]).strip()})
    return tuple(out)


def example_query_texts() -> list[str]:
    return [row["query"] for row in load_example_queries()]
