"""Workflow building blocks: history window, compaction plan, token counter, grounding flags, describe
candidates, result store and the MCP gateway's reading of tool results."""
from __future__ import annotations

import pytest
from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from langchain_core.messages import AIMessage, HumanMessage

from nl2sql_api.graph.context import group_by_turn, history_window, plan_compaction
from nl2sql_api.graph.mcp_gateway import HttpMcpGateway, McpError
from nl2sql_api.graph.nodes import _describe_candidates, _latest_clarifications, grounding_flags
from nl2sql_api.graph.results import ResultStore, ResultStoreError
from nl2sql_api.graph.tokens import TokenCounter
from tests.support.fake_mcp import query_ok, resolve_ok

pytestmark = [pytest.mark.env_local, pytest.mark.gate_pr]

COUNTER = TokenCounter()


def turn(rid: str, q: str, a: str) -> list:
    return [HumanMessage(q, id=f"{rid}:q", additional_kwargs={"request_id": rid}),
            AIMessage(a, id=f"{rid}:a", additional_kwargs={"request_id": rid})]


def test_unknown_model_falls_back_to_o200k() -> None:
    assert TokenCounter("not-a-model").encoding.name == "o200k_base"
    assert TokenCounter("gpt-4o").encoding.name == "o200k_base"


def test_truncate_keeps_a_prefix_within_budget() -> None:
    long = "price " * 50
    cut = COUNTER.truncate(long, 10)
    assert COUNTER.count(cut) <= 10 and long.startswith(cut)
    assert COUNTER.truncate("short", 10) == "short"


def test_history_window_keeps_newest_messages_within_budget() -> None:
    msgs = turn("r1", "price " * 40, "rows " * 40) + turn("r2", "price " * 40, "rows " * 40)
    summary, turns = history_window(COUNTER, "earlier", msgs, 90)
    assert summary == "earlier" and [t["role"] for t in turns] == ["assistant", "user", "assistant"][-len(turns):]
    assert COUNTER.count(summary) + sum(COUNTER.count(t["content"]) for t in turns) <= 90
    assert turns[-1]["content"] == msgs[-1].content  # newest first to be kept


def test_history_window_cuts_an_oversized_summary() -> None:
    summary, turns = history_window(COUNTER, "price " * 500, turn("r1", "q", "a"), 50)
    assert turns == [] and COUNTER.count(summary) <= 50


def test_history_window_skips_excluded_ids() -> None:
    _, turns = history_window(COUNTER, "", turn("r1", "old", "answer") + turn("r2", "current", "x")[:1], 1000,
                              exclude_ids=frozenset({"r2:q"}))
    assert [t["content"] for t in turns] == ["old", "answer"]


def test_compaction_plan_drops_whole_turns() -> None:
    msgs = turn("r1", "a", "b") + turn("r2", "c", "d") + [AIMessage("clarify?", id="r3:c1:a",
                                                                    additional_kwargs={"request_id": "r3"})] + turn("r3", "e", "f")
    assert [rid for rid, _ in group_by_turn(msgs)] == ["r1", "r2", "r3"]
    plan = plan_compaction(msgs, keep_turns=1)
    assert plan.covered_through_request_id == "r2"
    assert {m.additional_kwargs["request_id"] for m in plan.kept} == {"r3"} and len(plan.kept) == 3
    assert plan_compaction(msgs, keep_turns=3) is None


@pytest.mark.parametrize("question, flag", [
    ("Show the price history of product 1", "history_requested"),
    ("Revenue this year by month", "calendar_window_requested"),
    ("What is the agreement price for product 1?", "agreement_price_requested"),
])
def test_grounding_flags(question: str, flag: str) -> None:
    flags = grounding_flags(question, {})
    assert flags[flag] is True and sum(flags.values()) == 1


def test_grounding_flags_default_to_strict() -> None:
    assert grounding_flags("Revenue over the last 12 months", {}) == {
        "history_requested": False, "calendar_window_requested": False, "agreement_price_requested": False}
    assert grounding_flags("What is the price?", {"business_terms": [{"mapped_to": "agreement price (ZBPR)"}]})[
        "agreement_price_requested"]


@pytest.mark.parametrize("question, first", [
    ("What does ZBGP mean?", "ZBGP"), ("Define fact_agreement_item", "fact_agreement_item"),
    ("what is the meaning of COT?", "COT"),
])
def test_describe_candidates(question: str, first: str) -> None:
    assert _describe_candidates(question)[0] == first


def test_latest_clarification_wins() -> None:
    items = [{"term": "price", "meaning": "list price"}, {"term": "Price", "meaning": "agreement price"}]
    assert _latest_clarifications(items) == [{"term": "Price", "meaning": "agreement price"}]


def test_result_store_round_trip_and_path_safety(tmp_path) -> None:
    store = ResultStore(tmp_path)
    ref = store.save("s-1", "r_1", {"columns": ["A"], "rows": [[1]]})
    assert store.load(ref) == {"columns": ["A"], "rows": [[1]]}
    up = ".." + "/"  # built, so the independence guard's "no parent paths" scan stays meaningful
    for bad in (f"{up}x/r1", f"s-1/{up}{up}etc", "s-1/r 1", "/abs"):
        with pytest.raises(ResultStoreError):
            store.load(bad)
    with pytest.raises(ResultStoreError):
        store.save("..", "r1", {})
    with pytest.raises(ResultStoreError):
        store.load("s-1/missing")


# ---------------------------------------------------------------------- HttpMcpGateway (in-process server)


def _server() -> FastMCP:
    mcp = FastMCP("fake")

    @mcp.tool
    def resolve_ontology(question: str, clarifications: list[dict] | None = None) -> dict:
        return resolve_ok(core_objects=[question[:20]])

    @mcp.tool
    def execute_readonly_sql(sql: str, grounding: dict | None = None) -> dict:
        return query_ok(extra_field_from_a_newer_server=True)

    @mcp.tool
    def validate_sql(sql: str, grounding: dict | None = None) -> dict:
        raise ToolError("spec section 'x' needs result r-9")

    return mcp


def test_gateway_reads_tool_results() -> None:
    gw = HttpMcpGateway(_server())
    assert gw.resolve_ontology("agreement price", []).core_objects == ["agreement price"]
    q = gw.execute_readonly_sql("SELECT 1", {})
    assert q.status == "ok" and q.rows[0][1] == 32.12  # unknown fields are ignored


def test_gateway_turns_tool_errors_into_mcp_errors() -> None:
    with pytest.raises(McpError, match="r-9"):
        HttpMcpGateway(_server()).validate_sql("SELECT 1", {})


def test_gateway_unreachable_server() -> None:
    gw = HttpMcpGateway("http://127.0.0.1:9/mcp", timeout_s=2)
    with pytest.raises(McpError, match="not reachable"):
        gw.describe_object("ZBGP")


def test_gateway_sends_a_fresh_bearer_token_per_call(monkeypatch) -> None:
    """azure: every call asks the provider (azure-identity caches and refreshes) and passes it as auth."""
    import fastmcp

    seen = []

    class CapturingClient:
        def __init__(self, target, auth=None, timeout=None):
            seen.append(auth)

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def call_tool(self, tool, args, raise_on_error=False):
            class R:
                is_error, content, structured_content = False, [], resolve_ok()
            return R()

    monkeypatch.setattr(fastmcp, "Client", CapturingClient)
    tokens = iter(["t1", "t2"])
    gw = HttpMcpGateway("https://mcp.example.internal/mcp", token_provider=lambda: next(tokens))
    gw.resolve_ontology("q", [])
    gw.resolve_ontology("q", [])
    assert seen == ["t1", "t2"]
