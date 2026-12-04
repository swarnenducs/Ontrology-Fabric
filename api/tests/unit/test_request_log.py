"""Per-turn application log JSON projection."""
from __future__ import annotations

from nl2sql_api.graph.request_log import calls_to_api_entries, request_log_document


def test_request_log_document_shape() -> None:
    calls = [
        {"seq": 1, "kind": "llm", "name": "INTENT_ROUTER_PROMPT", "duration_ms": 12, "status": "ok"},
        {"seq": 2, "kind": "mcp", "name": "resolve_ontology", "duration_ms": 5, "status": "ok"},
    ]
    doc = request_log_document("abc", calls, latency_ms=40, route="POST /v1/sessions/{id}/messages")
    assert doc["request_id"] == "abc" and doc["latency_ms"] == 40
    assert doc["api"][0]["endpoint"] == "POST /v1/sessions/{id}/messages"
    assert doc["api"][1]["endpoint"] == "llm/INTENT_ROUTER_PROMPT"
    assert doc["api"][1]["logs"]["duration_ms"] == 12
    assert doc["api"][2]["endpoint"] == "mcp/resolve_ontology"


def test_calls_to_api_entries_passthrough() -> None:
    raw = [{"endpoint": "llm/X", "logs": {"seq": 1}}]
    assert calls_to_api_entries(raw) == raw


def test_request_log_document_includes_failure_outcome() -> None:
    doc = request_log_document(
        "eb0fae7d",
        [{"seq": 1, "kind": "mcp", "name": "generate_report", "duration_ms": 8, "status": "error",
          "error": "McpError: chart x column"}],
        answer="chart 'Agreement Prices Chart': x column 'Product Number' is not in result",
        status="failed",
        question="export prices ppt",
    )
    assert doc["status"] == "failed" and doc["question"] == "export prices ppt"
    outcome = doc["api"][-1]
    assert outcome["endpoint"] == "turn/outcome"
    assert outcome["logs"]["status"] == "failed"
    assert "Product Number" in outcome["logs"]["message"]


def test_request_log_document_skips_outcome_on_success() -> None:
    doc = request_log_document("ok1", [], answer="3 rows", status="answered")
    assert all(e["endpoint"] != "turn/outcome" for e in doc["api"])
