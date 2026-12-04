"""Deterministic follow-up intent hints (Plan/nextphase_followups.md §5.1).

Used before / with INTENT_ROUTER_PROMPT so why/how/explain-more / ops-on-this-result /
refine / help do not fall through to ontology grounding.
"""
from __future__ import annotations

import re
from typing import Any

ExplainFocus = str  # all | filters | objects | formula | sql | time_window | corrections

_FOLLOWUP_INTENTS = frozenset({"explain_previous", "result_followup", "refine_previous", "help"})


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").strip().lower())


# Business concepts that usually need a *new* query / procedure, not a prior-table op.
_NEW_METRIC = re.compile(
    r"\b("
    r"rebate|rebates|admin\s*fee|admin\s*fees|fee|fees|"
    r"discount|discounts|claim|claims|invoice|invoices|"
    r"cost|costs|volume|qty|quantity|asp|list\s*price|"
    r"walk-?away|corridor|target\s*price|margin\s*accret|"
    r"expire|expiry|expiration|start\s*date|end\s*date"
    r")\b",
    re.I,
)

# Pure ops that stay on the stored result even if the question also names an agreement.
_PURE_RESULT_OP = re.compile(
    r"\b("
    r"how\s*many(\s+rows)?|row count|columns?|"
    r"top\s*\d+|bottom\s*\d+|sort by|only (show|rows)|"
    r"what('?s| is) the (total|sum|average|avg|max|min)|"
    r"which .+ (highest|lowest|most|least)|"
    r"who .+ (most|highest|lowest|least)|"
    r"(customer|customers) order(ed|s)? most|order(ed|s)? most|"
    r"that table|this (table|result|data|list)|in (that|the) result|"
    r"from (that|the|this) (table|result|list)|lookup"
    r")\b",
    re.I,
)


def _asks_new_metric(q: str) -> bool:
    return bool(_NEW_METRIC.search(q))


def is_pure_result_op(question: str) -> bool:
    return bool(_PURE_RESULT_OP.search(_norm(question)))


def columns_cover_metric_ask(question: str, columns: list[str]) -> bool:
    """False when the question names a metric/concept absent from the prior result columns."""
    q = _norm(question)
    cues = [m.group(0).lower() for m in _NEW_METRIC.finditer(q)]
    if not cues:
        return True
    blob = " ".join(columns).lower().replace("_", " ")
    compact = re.sub(r"\s+", "", blob)
    for cue in cues:
        c = cue.replace(" ", "")
        if cue in blob or c in compact:
            return True
    return False


def suggest_followup(question: str) -> dict[str, Any] | None:
    """Return ``{intent, target_ref, focus?, confidence}`` or ``None`` if no strong hint."""
    q = _norm(question)
    if not q:
        return None

    # help / capabilities
    if re.search(r"\b(what can you do|what data (do you )?have|which questions can i ask|"
                 r"what (are you|can i) ask|help me get started|how do i use)\b", q):
        return {"intent": "help", "target_ref": None, "focus": None, "confidence": 0.9}

    # refine previous
    if re.search(r"\b(same for|break it down|only for|instead of|change (it|that) to|"
                 r"now (do|show|run)|for last (quarter|month|year)|by franchise)\b", q):
        return {"intent": "refine_previous", "target_ref": "T-1", "focus": None, "confidence": 0.85}

    # New business metric / entity ask → do NOT treat as ops-on-prior-table.
    # Observed miss: "any rebate given in this agreement …" matched "this agreement" → result_followup.
    if _asks_new_metric(q):
        return None

    # result follow-up (ops on the returned table only — not "this agreement/contract" alone)
    if re.search(
            r"\b("
            r"that table|this (table|result|data|list)|"
            r"in (that|the) result|"
            r"from (that|the|this) (table|result|list)|"
            r"top\s*\d+|bottom\s*\d+|how\s*many(\s+rows)?|"
            r"which .+ (highest|lowest|most|least)|"
            r"who .+ (most|highest|lowest|least)|"
            r"(customer|customers) order(ed|s)? most|"
            r"order(ed|s)? most|"
            r"what('?s| is) the (total|sum|average|avg|max|min)|"
            r"sort by|only (show|rows)|lookup"
            r")\b", q):
        return {"intent": "result_followup", "target_ref": "T-1", "focus": None, "confidence": 0.85}

    # explain previous — why / how / explain more / confidence / sql / filters
    focus: str | None = "all"
    if re.search(r"\b(show (me )?the sql|what (sql|query) did you|the query you ran)\b", q):
        focus = "sql"
    elif re.search(r"\b(which filter|what filter|why .+ exclud|rule reason)\b", q):
        focus = "filters"
    elif re.search(r"\b(which (table|object)|what (tables|objects))\b", q):
        focus = "objects"
    elif re.search(r"\b(formula|how is .+ calculat|metric definition)\b", q):
        focus = "formula"
    elif re.search(r"\b(as of|time window|date range|which period)\b", q):
        focus = "time_window"
    elif re.search(r"\b(how (much )?(are you |you )?confident|how sure|confidence|"
                   r"confident (on|about|in)|correction|did you (fix|retry))\b", q):
        focus = "corrections"
    elif re.search(r"\b(explain more|more detail|go deeper|elaborate)\b", q):
        focus = "all"

    explain_hit = bool(re.search(
        r"\b("
        r"last (response|answer|result)|previous (answer|response|result)|"
        r"how (did|do) you (get|achieve|achive|arrive|come up)|"
        r"how you (get|got|achieve|achive|derive)|"
        r"how (was|is) (that|this|the last) |"
        r"why (did|do) you |"
        r"explain(e)? (me )?(how|why|the last|this|that|the data|the result|the table|the above)|"
        r"explai?n(e)? the (data|result|table|answer|response)|"
        r"how (was )?it (produced|calculated|computed)|"
        r"how (much )?(are you |you )?confident|"
        r"confident (on|about|in) (the |this |that )?(above|answer|result)|"
        r"show (me )?the sql|which filter"
        r")\b", q))
    # Observed / informal: "can you explain me how you achive the last response"
    if not explain_hit and re.search(r"\bexplai?n(e)?\b", q) and re.search(
            r"\b(last|previous|above|achive|achieve|data|result|table|answer|response|confident)\b", q):
        explain_hit = True
    if explain_hit:
        return {"intent": "explain_previous", "target_ref": "T-1", "focus": focus, "confidence": 0.95}

    return None


def merge_router_decision(
    *,
    llm_intent: str,
    llm_target_ref: str | None,
    llm_focus: str | None,
    llm_confidence: float,
    llm_reason: str,
    hint: dict[str, Any] | None,
) -> dict[str, Any]:
    """Combine fast-path hint with LLM output (plan §5.1).

    Strong deterministic follow-up phrases (explain/result/refine/help) win when the LLM
    disagrees — observed production miss: ``can you explaine the data`` → describe_object.
    """
    conf = max(0.0, min(1.0, float(llm_confidence if llm_confidence is not None else 0.5)))
    if hint and hint.get("intent") in _FOLLOWUP_INTENTS:
        hint_conf = float(hint.get("confidence") or 0)
        if llm_intent == hint["intent"]:
            return {
                "intent": llm_intent,
                "target_ref": llm_target_ref or hint.get("target_ref"),
                "focus": llm_focus or hint.get("focus"),
                "confidence": max(conf, hint_conf),
                "reason": llm_reason,
            }
        # Prefer the regex fast-path for clear follow-up phrasing (typos included).
        if hint_conf >= 0.85:
            return {
                "intent": hint["intent"],
                "target_ref": hint.get("target_ref"),
                "focus": hint.get("focus"),
                "confidence": hint_conf,
                "reason": f"fast_path_override({llm_reason or llm_intent})",
            }
        if conf < 0.6:
            return {
                "intent": hint["intent"],
                "target_ref": hint.get("target_ref"),
                "focus": hint.get("focus"),
                "confidence": hint.get("confidence", 0.9),
                "reason": f"fast_path_override({llm_reason or llm_intent})",
            }
    return {
        "intent": llm_intent,
        "target_ref": llm_target_ref,
        "focus": llm_focus,
        "confidence": conf,
        "reason": llm_reason,
    }


def is_followup_intent(intent: str | None) -> bool:
    return intent in _FOLLOWUP_INTENTS
