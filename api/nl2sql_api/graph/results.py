"""Full (row-capped) query results, kept outside the checkpoint (plan.md §11, "Large results").

Workflow state keeps only a reference (``result_ref``) and a preview; the rows live in
``RESULTS_DIR/<session_id>/<request_id>.json`` so checkpoints stay small and "export my first question"
still works after compaction (CM-16). JSON keeps the values exactly as the MCP server returned them
(numbers, ISO dates, text), which is what the report tools take back.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


class ResultStoreError(ValueError):
    pass


def _check(value: str, what: str) -> str:
    if not _ID.match(value or ""):
        raise ResultStoreError(f"invalid {what}")
    return value


class ResultStore:
    def __init__(self, root: Path) -> None:
        self.root = root

    def _path(self, ref: str) -> Path:
        session_id, _, request_id = ref.partition("/")
        return self.root / _check(session_id, "session id") / f"{_check(request_id, 'request id')}.json"

    def save(self, session_id: str, request_id: str, result: dict[str, Any]) -> str:
        ref = f"{_check(session_id, 'session id')}/{_check(request_id, 'request id')}"
        path = self._path(ref)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
        return ref

    def load(self, ref: str) -> dict[str, Any]:
        path = self._path(ref)
        if not path.is_file():
            raise ResultStoreError(f"stored result {ref} is missing")
        return json.loads(path.read_text(encoding="utf-8"))
