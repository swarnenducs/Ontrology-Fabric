"""Deterministic follow-up intent hints (Plan/nextphase_followups.md §5.1).

Used before / with INTENT_ROUTER_PROMPT so why/how/explain-more / ops-on-this-result /
refine / help do not fall through to ontology grounding.
"""
from __future__ import annotations

import re
from typing import Any

ExplainFocus = str  # all | filters | objects | formula | sql | time_window | corrections

_FOLLOWUP_INTENTS = frozenset({"explain_previous", "result_followup", "refine_previous", "help", "draft_email",
                               "full_results"})


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").strip().lower())


# Business concepts that usually need a *new* query / procedure, not a prior-table op.
_NEW_METRIC = re.compile(
    r"\b("
    r"rebate|rebates|admin\s*fee|admin\s*fees|fee|fees|"
    r"discount|discounts|claim|claims|invoice|invoices|"
    r"cost|costs|volume|qty|quantity|asp|list\s*price|"
    r"walk-?away|corridor|target\s*price|margin\s*accret|"
    r"expir\w*|expar\w*|renew\w*|start\s*date|end\s*date"  # expiring / expires / typo "exparing"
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


# Write-ups over an earlier answer (drafted, never sent).
_EMAIL = re.compile(
    r"\b(draft|write|compose|prepare|create)\b.{0,40}\b(e-?mail|mail)\b"
    r"|\b(e-?mail|mail) (this|that|it|the (result|answer|findings?|table)|(it|this|that) to)\b"
    r"|\bturn (this|that|it) into an? (e-?mail|mail)\b",
    re.I,
)
# Plain-language / key-point summaries of the earlier answer.
_KEY_POINTS = re.compile(
    r"\b(key (points|takeaways|insights|findings)|takeaways|in (simple|plain|business) (terms|words|language)"
    r"|summari[sz]e (this|that|it|the (answer|result|table|above))|what does (this|that) mean)\b",
    re.I,
)


# Every row of an earlier table as a spreadsheet ("give me all the data in Excel", "download the full list").
_FULL_RESULTS = re.compile(
    r"\b(all|full|complete|whole|entire|every)\b.{0,30}\b(data|rows?|results?|records|table|list|lines)\b"
    r".{0,30}\b(excel|xlsx|spreadsheet|download|file)\b"
    r"|\b(excel|xlsx|spreadsheet)\b.{0,30}\b(all|full|complete|whole|entire|every)\b"
    r"|\b(download|export|send|give) (me )?(it|this|that|the (data|rows|result|results|table|list))"
    r" (to|as|in) (an? )?(excel|xlsx|spreadsheet)\b"
    r"|\bdownload (the )?(full|whole|complete|entire) (data|list|table|result|results)\b",
    re.I,
)
# A short "yes" to the answer's offer of every row in Excel.
_AFFIRM = re.compile(
    r"^(yes|yeah|yep|yup|sure|ok|okay|please|please do|go ahead|do it|y)\b"
    r"([ ,]+(please|thanks|thank you|send (it|them)|do it|go ahead|all of them|in excel))*[ .!]*$",
    re.I,
)
FULL_RESULTS_OFFER = "in Excel?"  # the closing words of the offer in the answer (see answer_payload)


def accepts_full_results_offer(question: str, last_answer: str | None) -> bool:
    """True for a bare yes right after an answer that offered every row in Excel."""
    return bool(last_answer and FULL_RESULTS_OFFER in last_answer and _AFFIRM.match(_norm(question)))


# A count or total broken down by something ("how many products in each class of trade", "revenue per
# franchise") needs a new grouped query: it is never answered by counting the rows of the previous table.
# Plain "by" is not enough on its own ("sort by price" is an op on the table).
_BREAKDOWN = re.compile(
    r"\b(each|every|per|for (each|every|all)|broken down|breakdown|split (by|into)|group(ed)? by|"
    r"by (class|cot|franchise|region|customer|product|agreement|contract|month|quarter|year|category|"
    r"segment|entity|state|country|type|trade))\b",
    re.I,
)


def asks_breakdown(question: str) -> bool:
    return bool(_BREAKDOWN.search(_norm(question)))


# Report formats come from the user's own words, never from the model alone: "export pdf" once produced a
# PowerPoint as well, because the router answered export_ppt.
_PDF = re.compile(r"\bpdf\b", re.I)
_PPT = re.compile(r"\b(pptx?|power ?point|slides?|slide ?deck|deck|presentation)\b", re.I)
_EXPORT_VERB = re.compile(
    r"\b(export\w*|download\w*|save|create|make|generate|build|produce|give|send|share|convert|turn|put|as|into)\b",
    re.I)
_EXPORT_WORDS = re.compile(r"\b(export\w*|download\w*|report|document|file)\b", re.I)


def named_export_formats(question: str) -> list[str]:
    """Report formats the question names, in the order the workflow renders them."""
    q = _norm(question)
    return [f for f, rx in (("pptx", _PPT), ("pdf", _PDF)) if rx.search(q)]


def clear_export_request(question: str) -> list[str]:
    """Formats for an unmistakable report request ("export pdf", "make slides"); empty when unclear.

    A format word plus an export verb, or a format word alone in a short message.
    """
    named = named_export_formats(question)
    q = _norm(question)
    return named if named and (_EXPORT_VERB.search(q) or len(q.split()) <= 4) else []


def check_export_decision(question: str, intent: str, formats: list[str]) -> tuple[str, list[str]]:
    """Hold the router's export decision to the user's words.

    - Named formats win: only those files are made.
    - An export with no format named makes one file (the one the intent implies), never two.
    - "Export" when the user said nothing about a file or report is a misroute: answer it as data.
    """
    if intent not in ("export_ppt", "export_pdf"):
        return intent, []
    named = named_export_formats(question)
    if named:
        return ("export_ppt" if "pptx" in named else "export_pdf"), named
    if not _EXPORT_WORDS.search(_norm(question)):
        return "data_query", []
    return intent, ["pptx" if intent == "export_ppt" else "pdf"]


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

    # draft an email / mail / message about an earlier answer (before explain: "email the last result")
    if _EMAIL.search(q):
        return {"intent": "draft_email", "target_ref": "T-1", "focus": None, "confidence": 0.95}

    # every row of the earlier table as an Excel file (before key points / result ops: "all rows in that table")
    if _FULL_RESULTS.search(q):
        return {"intent": "full_results", "target_ref": "T-1", "focus": None, "confidence": 0.95}

    # key points / plain-language summary of the earlier answer -> business explanation
    if _KEY_POINTS.search(q):
        return {"intent": "explain_previous", "target_ref": "T-1", "focus": "all", "confidence": 0.9}

    # refine previous
    if re.search(r"\b(same for|break it down|only for|instead of|change (it|that) to|"
                 r"now (do|show|run)|for last (quarter|month|year)|by franchise)\b", q):
        return {"intent": "refine_previous", "target_ref": "T-1", "focus": None, "confidence": 0.85}

    # New business metric / entity ask → do NOT treat as ops-on-prior-table.
    # Observed miss: "any rebate given in this agreement …" matched "this agreement" → result_followup.
    if _asks_new_metric(q):
        return None
    # "how many products in each class of trade": a new grouped count, not the previous table's row count.
    if asks_breakdown(q):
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
