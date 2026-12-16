"""Build a ``Workflow`` for tests: stub LLM with sensible defaults, fake MCP, a migrated SQLite context store,
the result store under tmp and the environment's checkpointer from the factory."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from sqlalchemy import func, select

from nl2sql_api.config import Settings
from nl2sql_api.db.checkpointer import get_checkpointer
from nl2sql_api.db.context_engine import get_context_engine, session_factory
from nl2sql_api.db.migrate import upgrade
from nl2sql_api.graph.nodes import Deps
from nl2sql_api.graph.results import ResultStore
from nl2sql_api.graph.store import TurnStore
from nl2sql_api.graph.tokens import TokenCounter
from nl2sql_api.graph.workflow import Workflow
from nl2sql_api.services.container import Services, build_services
from nl2sql_api.services.context_service import SummaryService
from tests.support.fake_mcp import PROC, FakeMcp
from tests.support.stub_llm import StubLLM

SESSION, USER = "s-1", "user-1"
Q1 = "What is the agreement price for each product on agreement 0000012345?"
SQL = "SELECT TOP (500) i.AGREEMENT_PROD_NUM, i.AGREEMENT_DERIVED_EA_AMOUNT FROM dbo.fact_agreement_item AS i"


def intent_for(question: str) -> dict[str, Any]:
    q = question.lower()
    if "export" in q and ("ppt" in q or "powerpoint" in q):
        return {"intent": "export_ppt", "export_formats": ["pptx", "pdf"] if "pdf" in q else ["pptx"],
                "confidence": 0.95}
    if "export" in q:
        return {"intent": "export_pdf", "confidence": 0.95}
    if q.startswith("end"):
        return {"intent": "end_session", "confidence": 0.95}
    if q.startswith("what does"):
        return {"intent": "describe_object", "confidence": 0.95}
    if "discount comparison" in q:
        return {"intent": "procedure_call", "confidence": 0.95}
    if "email" in q or " mail" in q:
        return {"intent": "draft_email", "target_ref": "T-1", "confidence": 0.95}
    if "key points" in q or "simple terms" in q or "show me the sql" in q:
        return {"intent": "explain_previous", "target_ref": "T-1",
                "focus": "sql" if "sql" in q else "all", "confidence": 0.95}
    if "what can you do" in q or "what data" in q:
        return {"intent": "help", "confidence": 0.95}
    if ("last response" in q or "previous answer" in q or "achive" in q or "achieve the last" in q
            or "explaine the data" in q or "explain the data" in q or "confident" in q):
        focus = "corrections" if "confident" in q else "all"
        return {"intent": "explain_previous", "target_ref": "T-1", "focus": focus, "confidence": 0.95}
    if "same for" in q or "break it down" in q:
        return {"intent": "refine_previous", "target_ref": "T-1", "confidence": 0.95}
    if "rebate" in q or "admin fee" in q:
        return {"intent": "data_query", "confidence": 0.95}
    if ("that table" in q or "this result" in q or "how many rows" in q or "howmany" in q
            or "order most" in q or "customer order" in q or "top 5" in q or "top 3" in q):
        return {"intent": "result_followup", "target_ref": "T-1", "confidence": 0.95}
    # High confidence so fast-path hints do not override ordinary data questions.
    return {"intent": "data_query", "confidence": 0.95}


GROUNDED = {"status": "ok", "strategy": "base_tables", "objects": ["dbo.fact_agreement_item"],
            "metrics": ["agreement_product_price_per_ea"],
            "business_terms": [{"term": "price", "mapped_to": "agreement price (ZBPR)", "confidence": 0.9}]}
NEEDS_CLARIFICATION = {"status": "needs_clarification", "clarifying_question": "Which price do you mean?",
                       "clarification_options": ["agreement price", "realized price or ASP", "list price"],
                       "business_terms": [{"term": "price", "mapped_to": "ambiguous", "confidence": 0.4}]}


def _default(name: str, payload: dict[str, Any]) -> Any:
    if name == "INTENT_ROUTER_PROMPT":
        return intent_for(payload["question"])
    if name == "GROUNDING_PROMPT":
        if "discount comparison" in payload["question"].lower():
            return {"status": "ok", "strategy": "procedure", "objects": [PROC]}
        return GROUNDED
    if name in ("SQL_GENERATION_PROMPT", "SQL_CORRECTION_PROMPT"):
        return {"sql": SQL, "objects_used": ["dbo.fact_agreement_item"],
                "metrics_used": ["agreement_product_price_per_ea"], "assumptions": ["prices are per each"]}
    if name == "PROCEDURE_PARAM_PROMPT":
        return {"procedure": PROC, "parameters": [{"name": "AGREEMENT_NUM", "value": "0000012345"},
                                                 {"name": "DISCOUNT_PCT", "value": "2.5"}]}
    if name == "ANSWER_SYNTHESIS_PROMPT":
        return {"answer": f"{payload['row_count']} products are priced.", "highlights": []}
    if name == "DOCUMENT_PLANNER_PROMPT":
        r = payload["results"][0]
        return {"title": "Agreement prices", "sections": [
            {"heading": "Prices", "kind": "table", "request_id": r["request_id"]}],
            "definitions_and_method": [{"request_id": r["request_id"], "question": r["question"],
                                        "objects": r["trace"]["objects"], "formulas": r["trace"]["formulas"],
                                        "filters": r["trace"]["filters"], "as_of": r["trace"]["as_of"],
                                        "data_mode": r["trace"]["data_mode"]}]}
    if name == "SESSION_SUMMARY_PROMPT":
        return {"summary_text": "The user looked at agreement prices.", "questions": [t["question"] for t in payload["turns"]],
                "objects_used": ["dbo.fact_agreement_item"], "metrics": [], "key_findings": [], "files": payload["files"],
                "not_documented_requests": [], "clarifications": []}
    if name == "EXPLAIN_TURN_PROMPT":
        return {"headline": "The answer lists the agreement prices for each product.",
                "key_points": [f"{payload['row_count']} products are priced on the agreement."],
                "how_it_was_worked_out": ["I used the agreement prices on file and left out cancelled lines."],
                "keep_in_mind": ["These figures come from the test copy of the data."], "next_questions": []}
    if name == "DRAFT_EMAIL_PROMPT":
        return {"subject": "Agreement prices", "recipient": None, "greeting": "Hi team,",
                "body": [f"{payload['row_count']} products are priced on the agreement."],
                "key_figures": [], "closing": "Happy to walk through the details."}
    if name == "ANALYST_AGENT_PROMPT":  # one query, then finish with it
        ran = any(getattr(m, "type", "") == "tool" for m in payload.get("history", []))
        if not ran:
            return {"name": "run_query", "args": {"sql": SQL, "purpose": "agreement prices"}}
        return {"name": "finish", "args": {"status": "answered", "query_id": "Q1",
                                           "summary": "Agreement prices per product."}}
    if name == "RESULT_REVIEW_PROMPT":
        return {"answers_question": True}
    if name == "CONTEXT_COMPACTION_PROMPT":
        return {"running_summary": f"Earlier: {len(payload['turns'])} messages about agreement prices.", "questions": [],
                "objects_used": [], "filters": [], "clarifications": [], "key_numbers": [], "files": [], "open_threads": []}
    raise AssertionError(f"no default for {name}")


def default_llm() -> StubLLM:
    return StubLLM(default=_default)


@dataclass
class Kit:
    settings: Settings
    llm: StubLLM
    mcp: FakeMcp
    store: TurnStore
    workflow: Workflow
    services: Services

    def ask(self, question: str, **kw):
        return self.workflow.run_turn(SESSION, USER, question, **kw)

    def answer(self, reply: str):
        return self.workflow.resume(SESSION, USER, reply)

    def state(self) -> dict[str, Any]:
        return self.workflow.graph.get_state(Workflow.config(SESSION, USER)).values

    def count(self, model) -> int:
        with self.store.sessions() as db:
            return db.scalar(select(func.count()).select_from(model))

    def rows(self, model) -> list:
        with self.store.sessions() as db:
            return list(db.scalars(select(model)).all())


def make_kit(settings: Settings, llm: StubLLM | None = None, mcp: FakeMcp | None = None) -> Kit:
    """Workflow + services on a migrated SQLite context store. Summary retries do not sleep."""
    settings = settings.model_copy(update={"SUMMARY_RETRY_BASE_S": 0.0})
    upgrade(get_context_engine(settings))
    llm = llm or default_llm()
    mcp = mcp or FakeMcp()
    sessions = session_factory(settings)
    store = TurnStore(sessions)
    results = ResultStore(settings.resolve(settings.RESULTS_DIR))
    summaries = SummaryService(settings, sessions, llm, results)
    deps = Deps(settings=settings, llm=llm, mcp=mcp, store=store, results=results,
                counter=TokenCounter(settings.LLM_CHAT_MODEL), summaries=summaries)
    workflow = Workflow(deps, get_checkpointer(settings))
    # eval_runner=None keeps /admin/eval/run at 503 in API tests and avoids pulling the root eval/ package.
    services = build_services(settings, llm=llm, mcp=mcp, workflow=workflow, summaries=summaries,
                              eval_runner=None)
    return Kit(settings, llm, mcp, store, workflow, services)
