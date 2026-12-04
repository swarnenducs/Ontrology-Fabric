"""Per-turn application log document (request_id + api[] endpoints) for DB / UI JSON.

Stored call rows stay compact ``{seq, kind, name, duration_ms, status, error}``; this module
projects them into the UI/API shape:

    {"request_id": "...", "api": [{"endpoint": "llm/INTENT_ROUTER_PROMPT", "logs": {...}}, ...]}
"""
from __future__ import annotations

from typing import Any


def calls_to_api_entries(calls: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for c in calls or []:
        if isinstance(c, dict) and "endpoint" in c and "logs" in c:
            out.append({"endpoint": str(c["endpoint"]), "logs": dict(c.get("logs") or {})})
            continue
        if not isinstance(c, dict):
            continue
        kind = str(c.get("kind") or "call")
        name = str(c.get("name") or "unknown")
        logs = {k: v for k, v in c.items() if k not in ("kind", "name")}
        out.append({"endpoint": f"{kind}/{name}", "logs": logs})
    return out


def request_log_document(
    request_id: str,
    calls: list[dict[str, Any]] | None,
    *,
    latency_ms: int | None = None,
    route: str | None = None,
    question: str | None = None,
    answer: str | None = None,
    status: str | None = None,
    intent: str | None = None,
) -> dict[str, Any]:
    api: list[dict[str, Any]] = []
    if route:
        api.append({"endpoint": route, "logs": {"kind": "http", "status": "ok"}})
    api.extend(calls_to_api_entries(calls))
    # Always surface failure / not-documented reason in the JSON log (even when call_log is empty).
    if status in ("failed", "unavailable", "error", "not_documented"):
        api.append({
            "endpoint": "turn/outcome",
            "logs": {"kind": "outcome", "status": status,
                     "message": (answer or "")[:2000]},
        })
    doc: dict[str, Any] = {"request_id": request_id, "api": api}
    if question is not None:
        doc["question"] = question
    if answer is not None:
        doc["answer"] = answer
    if status is not None:
        doc["status"] = status
    if intent is not None:
        doc["intent"] = intent
    if latency_ms is not None:
        doc["latency_ms"] = latency_ms
    return doc
