"""Block type → chat Markdown (+ optional Details hints). UI never reformats ``d`` (§5.6)."""
from __future__ import annotations

import json
from typing import Any, Callable

NULL_DISPLAY = "—"
CHAT_LIST_ITEMS = 50

RenderFn = Callable[[dict[str, Any]], str]


def _esc(value: Any) -> str:
    """Escape cell/label text so data cannot inject Markdown/HTML (keep apostrophes readable)."""
    text = NULL_DISPLAY if value is None else str(value)
    text = text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    return text.replace("|", "\\|").replace("`", "\\`").replace("[", "\\[").replace("]", "\\]")


def _cell_d(cell: Any) -> str:
    if isinstance(cell, dict):
        if cell.get("v") is None and not cell.get("d"):
            return NULL_DISPLAY
        return _esc(cell.get("d", NULL_DISPLAY))
    return _esc(cell)


def render_text(block: dict[str, Any]) -> str:
    return str(block.get("markdown") or "").strip()


def render_scalar(block: dict[str, Any]) -> str:
    label = _esc(block.get("label") or "Value")
    value = _cell_d(block.get("value"))
    unit = block.get("unit") or block.get("currency")
    as_of = block.get("as_of")
    extras = []
    if unit:
        extras.append(_esc(unit))
    if as_of:
        extras.append(f"as of {_esc(as_of)}")
    suffix = f" · {' · '.join(extras)}" if extras else ""
    return f"<div style='font-size:1.6rem;font-weight:600;line-height:1.2'>{value}</div>\n**{label}**{suffix}"


def render_record(block: dict[str, Any]) -> str:
    lines = []
    if block.get("title"):
        lines.append(f"**{_esc(block['title'])}**")
    lines += ["| | |", "| --- | --- |"]
    for field in block.get("fields") or []:
        lines.append(f"| {_esc(field.get('label'))} | {_cell_d(field.get('value'))} |")
    return "\n".join(lines)


def render_list(block: dict[str, Any]) -> str:
    lines = []
    if block.get("label"):
        lines.append(f"**{_esc(block['label'])}**")
    items = list(block.get("items") or [])[:CHAT_LIST_ITEMS]
    lines.extend(f"- {_cell_d(item)}" for item in items)
    total = int(block.get("total_items") or len(items))
    if total > len(items):
        lines.append(f"- … +{total - len(items)} more — see Results")
    return "\n".join(lines)


_RIGHT = {"currency", "unit_price", "quantity", "count", "measure", "percent"}


def render_table(block: dict[str, Any]) -> str:
    """The table goes inline, right under the answer (Copilot style): the preview rows the API sent, with a
    footer that says how many rows are shown. The full table and downloads stay under Details ▸ Results."""
    cols = list(block.get("columns") or [])
    rows = list(block.get("rows") or [])
    total = int(block.get("total_rows") or len(rows))
    title = _esc(block.get("title") or "Results")
    if not rows or not cols:
        return f"**{title}:** {total:,} rows — see Details ▸ Results"
    header = "| " + " | ".join(_esc(c.get("label") or c.get("key") or "") for c in cols) + " |"
    sep = "| " + " | ".join("---:" if c.get("semantic_type") in _RIGHT else "---" for c in cols) + " |"
    body = ["| " + " | ".join(_cell_d(cell) for cell in row) + " |" for row in rows]
    parts = []
    if block.get("title"):
        parts.append(f"**{title}**")
    parts.append("\n".join([header, sep, *body]))
    shown = int(block.get("row_count_shown") or len(rows))
    if total > shown or block.get("truncated"):
        # The API follows a long table with its own offer of every row in Excel, so the footer stays short.
        parts.append(f"<span class='table-foot'>Showing {shown:,} of {total:,} rows</span>")
    else:
        parts.append(f"<span class='table-foot'>{total:,} row{'s' if total != 1 else ''}</span>")
    return "\n\n".join(parts)


def render_notice(block: dict[str, Any]) -> str:
    level = (block.get("level") or "info").lower()
    title = _esc(block.get("title") or level.title())
    # Preserve multi-line gap details in chat markdown.
    message = _esc(block.get("message") or "").replace("\n", "\n\n")
    return f"<span class='notice notice-{_esc(level)}'>{title}</span> {message}"


def render_clarification(block: dict[str, Any]) -> str:
    text = str(block.get("question") or "Could you clarify?")
    if block.get("options"):
        text += "\n\nChoose one of the options below, or type your own answer."
    return text


def render_file(block: dict[str, Any]) -> str:
    name = _esc(block.get("file_name") or block.get("file_id") or "file")
    if block.get("source") == "result":  # every row of an earlier table, saved by the app
        rows = block.get("row_count")
        size = f" ({rows:,} rows)" if isinstance(rows, int) else ""
        return f"<span class='file-chip'>Excel file: {name}{size}</span> saved under <b>Details ▸ Downloads</b>"
    url = block.get("download_url") or ""
    return f"**File:** {name} — see Downloads" + (f" (`{ _esc(url) }`)" if url else "")


def render_chart(block: dict[str, Any]) -> str:
    title = _esc(block.get("title") or "Chart")
    return f"**Chart:** {title} ({_esc(block.get('chart_type') or 'chart')}) — see Results"


def render_email(block: dict[str, Any]) -> str:
    """A draft email as a card: subject, optional recipient, then the body as plain paragraphs. The chat's
    copy button copies the whole message."""
    subject = _esc(block.get("subject") or "(no subject)")
    to = f"<br><b>To:</b> {_esc(block['to'])}" if block.get("to") else ""
    body = "<br>".join(_esc(line) for line in str(block.get("body_text") or "").split("\n"))
    return (f"<div class='email-card'><div class='email-head'><b>Subject:</b> {subject}{to}</div>"
            f"<div class='email-body'>{body}</div></div>")


def render_unknown(block: dict[str, Any]) -> str:
    raw = json.dumps(block, ensure_ascii=False, indent=2, default=str)
    return ("**Unrecognised response type**\n\n"
            f"<details><summary>`{_esc(block.get('type'))}`</summary>\n\n```json\n{raw}\n```\n</details>")


RENDERERS: dict[str, RenderFn] = {
    "text": render_text,
    "scalar": render_scalar,
    "record": render_record,
    "list": render_list,
    "table": render_table,
    "notice": render_notice,
    "clarification": render_clarification,
    "file": render_file,
    "chart": render_chart,
    "email": render_email,
}


def render_blocks(blocks: list[dict[str, Any]] | None) -> str:
    parts: list[str] = []
    for block in blocks or []:
        if not isinstance(block, dict):
            parts.append(render_unknown({"type": "invalid", "value": block}))
            continue
        render = RENDERERS.get(str(block.get("type")), render_unknown)
        try:
            parts.append(render(block))
        except Exception:  # noqa: BLE001 - never fail the whole message
            parts.append(render_unknown(block))
    return "\n\n".join(p for p in parts if p).strip()


def envelope_from_event(event: str, data: dict[str, Any]) -> dict[str, Any] | None:
    """Prefer typed envelope; otherwise synthesize one from legacy SSE fields."""
    if isinstance(data.get("payload"), dict) and data["payload"].get("payload_version") == "1.0":
        return data["payload"]
    if data.get("payload_version") == "1.0" and isinstance(data.get("blocks"), list):
        return {
            "payload_version": "1.0",
            "status": data.get("status") or "answer",
            "request_id": data.get("request_id"),
            "as_of": data.get("as_of"),
            "blocks": data["blocks"],
            "grounding_trace": data.get("trace") or data.get("grounding_trace"),
            "files": data.get("files") or [],
        }
    # Legacy mapping
    if event == "answer":
        blocks: list[dict[str, Any]] = []
        if data.get("answer"):
            blocks.append({"type": "text", "markdown": data["answer"]})
        for f in data.get("files") or []:
            blocks.append({"type": "file", **f, "download_url": f.get("download_url") or f"/v1/exports/{f.get('file_id')}"})
        return {"payload_version": "1.0", "status": "answer", "request_id": data.get("request_id"),
                "blocks": blocks, "grounding_trace": data.get("trace"), "files": data.get("files") or []}
    if event == "clarification":
        q = data.get("question") or {}
        return {"payload_version": "1.0", "status": "clarification", "request_id": data.get("request_id"),
                "blocks": [{"type": "clarification", "question": q.get("question") or "Could you clarify?",
                            "options": q.get("options") or [], "allow_free_text": True, "kind": q.get("kind")}],
                "grounding_trace": None, "files": []}
    if event == "not_documented":
        reason = (data.get("message") or "").removeprefix("NOT_DOCUMENTED:").strip()
        return {"payload_version": "1.0", "status": "not_documented", "request_id": data.get("request_id"),
                "blocks": [{"type": "notice", "level": "warning", "code": "NOT_DOCUMENTED",
                            "title": "Not documented",
                            "message": f"This isn't documented in the Gold Layer ontology: {reason}. "
                                       "It has been logged for the data team."}],
                "grounding_trace": None, "files": []}
    if event == "error":
        message = data.get("message") or "The question could not be answered."
        local = any(m in message for m in ("UNAVAILABLE_LOCALLY", "LOCAL_UNSUPPORTED"))
        return {"payload_version": "1.0",
                "status": "unavailable" if local else "error",
                "request_id": data.get("request_id"),
                "blocks": [{"type": "notice",
                            "level": "info" if local else "error",
                            "code": "UNAVAILABLE" if local else "FAILED",
                            "title": "Available only in the Azure environment" if local else "Could not answer",
                            "message": message}],
                "grounding_trace": None, "files": []}
    return None


def details_from_blocks(blocks: list[dict[str, Any]] | None) -> dict[str, Any]:
    """Extract a simple Results preview from the first tabular/scalar/record/list block."""
    out: dict[str, Any] = {"headers": None, "rows": None, "note": ""}
    for block in blocks or []:
        t = block.get("type")
        if t == "table":
            cols = block.get("columns") or []
            out["headers"] = [c.get("label") or c.get("key") for c in cols]
            out["rows"] = [[(c or {}).get("d", NULL_DISPLAY) for c in row] for row in (block.get("rows") or [])]
            total = block.get("total_rows")
            shown = block.get("row_count_shown") or len(out["rows"] or [])
            out["note"] = f"Showing {shown} of {total} row(s)." if total is not None else ""
            if block.get("truncated"):
                out["note"] = (out["note"] + " Preview truncated — use Results paging or download.").strip()
            return out
        if t == "scalar":
            out["headers"] = [block.get("label") or "Value"]
            out["rows"] = [[(block.get("value") or {}).get("d", NULL_DISPLAY)]]
            return out
        if t == "record":
            fields = block.get("fields") or []
            out["headers"] = [f.get("label") for f in fields]
            out["rows"] = [[(f.get("value") or {}).get("d", NULL_DISPLAY) for f in fields]]
            return out
        if t == "list":
            out["headers"] = [block.get("label") or "Value"]
            out["rows"] = [[(item or {}).get("d", NULL_DISPLAY)] for item in (block.get("items") or [])]
            return out
    return out
