"""API payloads -> what Gradio shows (plan_ui.md §5, §6). Pure functions, no Gradio and no network, so they are
unit-tested on their own. Chat messages are Gradio's messages format: ``{"role", "content", "metadata"}``.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from typing import Any

from nl2sql_ui.example_queries import example_query_texts
from nl2sql_ui.renderers import envelope_from_event, render_blocks

LOCAL_ONLY_MARKERS = ("UNAVAILABLE_LOCALLY", "LOCAL_UNSUPPORTED")
COMPACTION_NOTE = "Earlier turns were summarized to keep the conversation within limits."
SIGN_IN_AGAIN = "Your sign-in has expired. Please sign in again."
LABEL_ICONS = {"final": "✓", "provisional": "◐", "pending": "○", "none": "·"}
LABEL_TEXT = {"final": "Final summary", "provisional": "Provisional summary (the session continued or is still open)",
              "pending": "Summary pending", "none": "No summary yet"}
# Canonical prompts from ``eval/example_queries.json`` (kept as query text).
EXAMPLE_QUESTIONS = example_query_texts()
# Starter chips in the empty chat (label, question): short documented questions that answer locally.
STARTER_QUESTIONS = [
    ("Agreement prices", "What is the agreement price for each product on agreement 0000012345?"),
    ("Customers on an agreement", "Which end customers are covered by agreement 0000012345?"),
    ("Margin by franchise", "Gross margin % by franchise for the last 12 months"),
    ("What a code means", "What does ZBGP mean?"),
]


def user_message(text: str) -> dict[str, Any]:
    return {"role": "user", "content": text}


def request_tag(request_id: str) -> str:
    return f"<span class='req-tag' title='{request_id}'>req {request_id[:8]}</span>"


def with_request_id(msg: dict[str, Any], request_id: str) -> dict[str, Any]:
    """Attach the turn id as a small footer tag (Details ▸ Request logs looks it up). No ``metadata`` title:
    in Gradio a title turns the message into a collapsed box and hides the answer."""
    if not request_id or msg.get("role") != "assistant":
        return msg
    out = dict(msg)
    body = str(out.get("content") or "")
    if request_id[:8] not in body:
        out["content"] = f"{body}\n\n{request_tag(request_id)}"
    return out


def progress_message(labels: list[str], done: bool, *, api_hits: list[str] | None = None) -> dict[str, Any]:
    """One collapsible message listing the steps of the turn (Gradio ``metadata`` title + status).

    ``api_hits`` are visible HTTP endpoints the UI is calling / has called for this ask.
    """
    lines = [f"{'✓' if done or i < len(labels) - 1 else '…'} {label}" for i, label in enumerate(labels)]
    if api_hits:
        lines.append("")
        lines.append("**API hits**")
        lines.extend(f"- `{h}`" for h in api_hits)
    body = "\n".join(lines)
    return {"role": "assistant", "content": body or "…",
            "metadata": {"title": "Steps" if done else "Working…", "status": "done" if done else "pending"}}


def api_activity_markdown(*, base_url: str | None, hits: list[str] | None = None,
                          connected: bool | None = None) -> str:
    """Live strip under the env/Connect controls: current API base + recent URL hits."""
    status = ""
    if connected is True:
        status = " · **connected**"
    elif connected is False:
        status = " · **not connected**"
    lines = [f"**API:** `{base_url or '—'}`{status}"]
    if hits:
        lines.append("**Recent hits**")
        lines.extend(f"- `{h}`" for h in hits[-8:])
    else:
        lines.append("_No API hit yet — click **Connect** or **Send**._")
    return "\n".join(lines)


def format_url_hits(hits: list[dict[str, Any]] | None, *, inflight: str | None = None) -> list[str]:
    """Human-readable endpoint lines for the Working… bubble and the activity strip."""
    out: list[str] = []
    if inflight:
        out.append(f"{inflight}  (in flight…)")
    for h in hits or []:
        if not isinstance(h, dict):
            continue
        endpoint = str(h.get("endpoint") or "")
        logs = h.get("logs") or {}
        status = logs.get("status")
        ms = logs.get("duration_ms")
        extra = []
        if status is not None:
            extra.append(str(status))
        if ms is not None:
            extra.append(f"{ms} ms")
        out.append(f"{endpoint}" + (f"  → {' · '.join(extra)}" if extra else ""))
    return out


def terminal_message(event: str, data: dict[str, Any]) -> dict[str, Any]:
    """The assistant's reply for the event that ends a turn (plan_ui.md §5.2 / §5.6)."""
    envelope = envelope_from_event(event, data)
    if envelope and envelope.get("blocks"):
        text = render_blocks(envelope["blocks"])
        if event == "answer" and data.get("files") and "Downloads" not in text:
            text += "\n\nThe files are in the **Downloads** tab."
        # Plain messages only: a ``metadata`` title would fold the reply into a collapsed box. The notice
        # block already carries the title ("Not documented", "Could not answer", ...).
        if envelope.get("status") == "error" and "Try rephrasing" not in text and event == "error":
            text += "\n\nTry rephrasing it, or name the measure and the filter you mean."
        return {"role": "assistant", "content": text or (data.get("answer") or "")}
    # Absolute fallback (should be rare)
    if event == "answer":
        text = data.get("answer") or ""
        if data.get("files"):
            text += "\n\nThe files are in the **Downloads** tab."
        return {"role": "assistant", "content": text}
    if event == "clarification":
        q = data.get("question") or {}
        text = q.get("question") or "Could you clarify?"
        if q.get("options"):
            text += "\n\nChoose one of the options below, or type your own answer."
        return {"role": "assistant", "content": text}
    if event == "not_documented":
        reason = (data.get("message") or "").removeprefix("NOT_DOCUMENTED:").strip()
        return {"role": "assistant", "content": (
            f"**Not documented.** This isn't documented in the Gold Layer ontology: {reason}\n\n"
            "It has been logged for the data team.")}
    message = data.get("message") or "The question could not be answered."
    if any(m in message for m in LOCAL_ONLY_MARKERS):
        return {"role": "assistant", "content": f"**Available only in the Azure environment.** {message}"}
    return {"role": "assistant", "content": f"**The question could not be answered.** {message}\n\n"
                                            "Try rephrasing it, or name the measure and the filter you mean."}


def error_message(message: str) -> dict[str, Any]:
    return {"role": "assistant", "content": f"**Problem:** {message}"}


def clarify_options(data: dict[str, Any]) -> list[str]:
    return [str(o) for o in ((data.get("question") or {}).get("options") or [])]


# ------------------------------------------------------------------------------------ details tabs
def trace_markdown(trace: dict[str, Any] | None, environment: str) -> str:
    if not trace:
        return "_No grounding trace for this reply._"
    lines = ["### What this answer is based on"]

    def block(title: str, items: list[str]) -> None:
        if items:
            lines.append(f"**{title}**")
            lines.extend(f"- `{i}`" if title in ("Objects", "Joins") else f"- {i}" for i in items)

    block("Objects", trace.get("objects") or [])
    block("Metrics", trace.get("metrics") or [])
    block("Formulas", trace.get("formulas") or [])
    block("Filters and rules", trace.get("filters") or [])
    block("Joins", trace.get("joins") or [])
    block("Caveats", trace.get("caveats") or [])
    facts = [f"as of **{trace['as_of']}**" if trace.get("as_of") else None,
             f"{trace['row_count']} row(s)" if trace.get("row_count") is not None else None,
             "row cap reached" if trace.get("truncated") else None,
             f"data: {'local mirror (synthetic)' if trace.get('data_mode') == 'local_mirror' else 'Fabric Gold'}"
             if trace.get("data_mode") else None, f"environment: {environment.upper()}"]
    lines.append(" · ".join(f for f in facts if f))
    return "\n".join(lines)


def calls_markdown(calls: list[dict[str, Any]] | None, *, latency_ms: int | None = None) -> str:
    """Underlying LLM/MCP calls for the last turn (Details → API calls)."""
    if not calls:
        return "_No underlying API calls recorded for this reply._"
    lines = ["### Underlying API calls"]
    if latency_ms is not None:
        lines.append(f"Turn latency: **{latency_ms}** ms")
    lines.append("")
    lines.append("| # | Kind | Name | ms | Status |")
    lines.append("| ---: | --- | --- | ---: | --- |")
    for c in calls:
        kind = str(c.get("kind") or "").upper() or "?"
        name = str(c.get("name") or "?")
        ms = c.get("duration_ms")
        status = str(c.get("status") or "ok")
        if c.get("error"):
            status = f"{status} ({c['error']})"
        lines.append(f"| {c.get('seq', '')} | {kind} | `{name}` | {ms if ms is not None else '—'} | {status} |")
    return "\n".join(lines)


def request_log_json(doc: dict[str, Any] | None) -> str:
    """Pretty JSON for the Request logs tab: ``{request_id, api:[{endpoint, logs}]}``."""
    if not doc:
        return "{\n  \"request_id\": null,\n  \"api\": []\n}"
    return json.dumps(doc, indent=2, ensure_ascii=False, default=str)


def merge_request_log(
    *,
    request_id: str | None,
    server_log: dict[str, Any] | None = None,
    url_hits: list[dict[str, Any]] | None = None,
    ui_respond: dict[str, Any] | None = None,
    env: str | None = None,
) -> dict[str, Any]:
    """Compose the Request logs document: URL hits (Send) + server LLM/MCP + UI respond."""
    api: list[dict[str, Any]] = []
    for hit in url_hits or []:
        if isinstance(hit, dict) and hit.get("endpoint"):
            api.append({"endpoint": str(hit["endpoint"]), "logs": dict(hit.get("logs") or {})})
    for entry in (server_log or {}).get("api") or []:
        if isinstance(entry, dict) and entry.get("endpoint"):
            api.append({"endpoint": str(entry["endpoint"]), "logs": dict(entry.get("logs") or {})})
    if ui_respond:
        api.append({"endpoint": "ui/respond", "logs": {"kind": "ui_respond", **ui_respond}})
    doc: dict[str, Any] = {"request_id": request_id, "api": api}
    if env:
        doc["env"] = env
    if server_log:
        for key in ("question", "answer", "status", "intent", "latency_ms"):
            if server_log.get(key) is not None and key not in doc:
                doc[key] = server_log[key]
    return doc


def request_choices(turns: dict[str, str] | None) -> list[tuple[str, str]]:
    """Dropdown labels for request ids seen in this chat (newest last → reverse for UI)."""
    ids: list[str] = []
    seen: set[str] = set()
    for rid in (turns or {}).values():
        if rid and rid not in seen:
            seen.add(rid)
            ids.append(rid)
    return [(f"req {rid[:8]}… ({rid})", rid) for rid in reversed(ids)]


def results_note(result: dict[str, Any]) -> str:
    shown, total = result.get("shown", 0), result.get("row_count", 0)
    note = f"Showing {shown} of {total} row(s)."
    if result.get("truncated"):
        note += " The query hit the row cap; the export files contain every returned row."
    return note


# ------------------------------------------------------------------------------------ history
def _parse(ts: str | datetime) -> datetime:
    dt = ts if isinstance(ts, datetime) else datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def group_of(ts: str | datetime, now: datetime) -> str:
    dt = _parse(ts)
    if dt.date() == now.date():
        return "Today"
    if now - dt < timedelta(days=7):
        return "This week"
    return "Older"


def history_choices(items: list[dict[str, Any]], now: datetime | None = None) -> list[tuple[str, str]]:
    """Sidebar entries (label, session_id), newest first, labelled with their group and summary state."""
    now = now or datetime.now(timezone.utc)
    out = []
    for s in items:
        title = (s.get("title") or "Untitled session").strip()
        title = title if len(title) <= 48 else title[:47] + "…"
        icon = LABEL_ICONS.get(s.get("summary_label", "none"), "·")
        out.append((f"{group_of(s['last_activity_at'], now)} · {title} {icon}", s["session_id"]))
    return out


def session_card(detail: dict[str, Any]) -> str:
    """The 'Selected session' card: summary (final or provisional), objects used, files."""
    label = detail.get("summary_label", "none")
    lines = [f"#### {detail.get('title') or 'Untitled session'}",
             f"{LABEL_ICONS.get(label, '·')} {LABEL_TEXT.get(label, label)} · {detail.get('turns', 0)} turn(s)"]
    if detail.get("summary_text"):
        lines += ["", detail["summary_text"]]
    if detail.get("objects_used"):
        lines += ["", "**Objects used:** " + ", ".join(f"`{o}`" for o in detail["objects_used"])]
    if detail.get("files"):
        lines += ["", "**Files:** " + ", ".join(f"{f['format'].upper()} ({f['file_id'][:8]})" for f in detail["files"])]
    return "\n".join(lines)


def thread_messages(body: dict[str, Any]) -> list[dict[str, Any]]:
    """``GET /messages`` -> chatbot messages for Resume (compacted turns shown as one summary note)."""
    out: list[dict[str, Any]] = []
    if body.get("running_summary"):
        out.append({"role": "assistant", "content": body["running_summary"],
                    "metadata": {"title": "Earlier in this session (summarized)"}})
    for m in body.get("messages", []):
        content = m.get("text") or ""
        payload = m.get("payload")
        if m.get("role") == "assistant" and isinstance(payload, dict) and payload.get("blocks"):
            content = render_blocks(payload["blocks"]) or content
        out.append({"role": m["role"], "content": content})
    return out


def status_pills(*, api_ok: bool | None, mcp_ok: bool | None) -> str:
    """Header connection chips: green when up, red when down, muted when unknown."""
    def pill(label: str, ok: bool | None) -> str:
        if ok is True:
            cls, title = "status-ok", "up"
        elif ok is False:
            cls, title = "status-bad", "down"
        else:
            cls, title = "status-bad", "unknown"
        return (f"<span class='status-pill {cls}' title='{title}'>"
                f"<span class='dot'></span>{label}</span>")
    return ("<div class='status-row'>"
            f"{pill('API connected', api_ok)}{pill('MCP available', mcp_ok)}"
            "</div>")


def context_meter(ctx: dict[str, Any] | None) -> str:
    if not ctx:
        return "Context: no session yet"
    used, budget = int(ctx.get("context_tokens") or 0), int(ctx.get("budget_tokens") or 1)
    pct = min(100, round(100 * used / budget))
    bar = "█" * (pct // 10) + "░" * (10 - pct // 10)
    text = f"Context {bar} {pct}% · {used:,} / {budget:,} tokens"
    if ctx.get("compaction_count"):
        text += f" · {ctx['compaction_count']} compaction(s)"
    return text


def quick_replies(payload: dict[str, Any] | None) -> list[dict[str, str]]:
    """One-click answers to an offer in the answer: a ``MORE_ROWS`` notice ("Would you like all 250 rows in
    Excel?") becomes a button that simply replies "yes"."""
    blocks = (payload or {}).get("blocks") or []
    if not any(b.get("type") == "notice" and b.get("code") == "MORE_ROWS" for b in blocks):
        return []
    total = next((b.get("total_rows") for b in blocks if b.get("type") == "table"), None)
    label = f"Yes, all {int(total):,} rows in Excel" if total else "Yes, all rows in Excel"
    return [{"label": label, "text": "yes"}]
