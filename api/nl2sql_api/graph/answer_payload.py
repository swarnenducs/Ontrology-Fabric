"""Typed answer payloads for chat UIs (improvement plan §5.6 / docs/typed_answer_payload_contract.md).

The API decides shape and formats every display string (``d``). Clients render ``blocks`` in order and
never reformat numbers or guess table-vs-scalar from cell values.
"""
from __future__ import annotations

import csv
import io
import math
import re
import zipfile
from decimal import Decimal, InvalidOperation
from typing import Any, Literal

PAYLOAD_VERSION = "1.0"
CHAT_TABLE_ROWS = 10  # rows shown inline under the answer; more rows -> an offer of every row in Excel
CHAT_TABLE_COLS = 12
CHAT_LIST_ITEMS = 50
NULL_DISPLAY = "—"

ValueType = Literal["integer", "decimal", "float", "string", "date", "boolean"]
SemanticType = Literal[
    "currency", "unit_price", "percent", "quantity", "count", "identifier", "code",
    "category", "date", "flag", "text", "measure",
]
PayloadStatus = Literal["answer", "clarification", "not_documented", "error", "unavailable"]

_ID_NAME = re.compile(
    r"(?:^|_)(id|num|number|code|sku|key)(?:$|_)", re.IGNORECASE,
)
_PCT_NAME = re.compile(r"(pct|percent|percentage|rate)$", re.IGNORECASE)
_CUR_NAME = re.compile(r"(revenue|amount|price|cost|fee|sales|margin(?!_pct)|asp)", re.IGNORECASE)
_QTY_NAME = re.compile(r"(qty|quantity|units|volume|count|n_)", re.IGNORECASE)
_DATE_NAME = re.compile(r"(date|as_of|thru|through|month|year|day)", re.IGNORECASE)
_LEADING_ZERO_ID = re.compile(r"^0\d+$")
_ISO_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}")


# ------------------------------------------------------------------------------------ cells / columns


def value_cell(raw: Any, *, value_type: ValueType | None = None,
               semantic_type: SemanticType | None = None, currency: str | None = None,
               scale: str | int | None = None) -> dict[str, Any]:
    """Raw value + server-formatted display string."""
    if raw is None:
        return {"v": None, "d": NULL_DISPLAY}
    vt = value_type or infer_value_type(raw)
    st = semantic_type or "text"
    if st == "identifier" or vt == "string":
        text = str(raw)
        return {"v": text, "d": text}
    if vt == "boolean" or isinstance(raw, bool):
        flag = bool(raw)
        return {"v": flag, "d": "Yes" if flag else "No"}
    if vt == "date" or (isinstance(raw, str) and _ISO_DATE.match(raw)):
        text = str(raw)[:10] if isinstance(raw, str) else str(raw)
        return {"v": text, "d": text}
    if st == "percent":
        return _percent_cell(raw, scale=scale)
    if st in ("currency", "unit_price", "measure", "quantity", "count") or vt in ("integer", "decimal", "float"):
        return _number_cell(raw, vt=vt, currency=currency if st in ("currency", "unit_price") else None)
    text = str(raw)
    return {"v": text if vt == "string" else raw, "d": text}


def _percent_cell(raw: Any, *, scale: str | int | None) -> dict[str, Any]:
    try:
        num = Decimal(str(raw))
    except (InvalidOperation, ValueError):
        return {"v": str(raw), "d": str(raw)}
    # Documented percents often arrive as ratio (0.153) or already percent (15.3). Prefer payload scale.
    if scale == "percent" or (isinstance(scale, int) and scale == 0):
        shown = num
        v = format(num, "f")
    elif abs(num) <= 1 or scale == "ratio":
        shown = num * 100
        v = format(num, "f")
    else:
        shown = num
        v = format(num, "f")
    # Trim trailing zeros but keep one decimal when useful
    text = f"{shown.normalize():f}".rstrip("0").rstrip(".")
    if "." not in text:
        text = f"{shown:.1f}".rstrip("0").rstrip(".") or "0"
    return {"v": v, "d": f"{text}%"}


def _number_cell(raw: Any, *, vt: ValueType, currency: str | None) -> dict[str, Any]:
    if isinstance(raw, bool):
        return {"v": raw, "d": "Yes" if raw else "No"}
    if isinstance(raw, int) and not isinstance(raw, bool):
        d = f"{raw:,}"
        if currency:
            d = f"{currency} {d}"
        return {"v": raw, "d": d}
    try:
        dec = Decimal(str(raw))
    except (InvalidOperation, ValueError):
        return {"v": str(raw), "d": str(raw)}
    if not dec.is_finite():
        return {"v": str(raw), "d": str(raw)}
    # Keep exact decimal string in v when source looks fractional / was a string
    if vt == "decimal" or isinstance(raw, str) or (isinstance(raw, float) and not float(raw).is_integer()):
        v = format(dec, "f") if isinstance(raw, str) or vt == "decimal" else raw
        # Display: thousands sep, trim useless trailing zeros but keep up to 2 for money-like values
        quant = dec.quantize(Decimal("0.01")) if abs(dec) >= 1 or currency else dec
        d = f"{quant:,.2f}" if currency or abs(dec) >= 1 else format(dec.normalize(), "f")
        if currency:
            d = f"{currency} {d}"
        return {"v": v if isinstance(v, str) else (format(Decimal(str(raw)), "f") if vt == "decimal" else raw), "d": d}
    d = f"{int(dec):,}"
    if currency:
        d = f"{currency} {d}"
    return {"v": int(dec), "d": d}


def infer_value_type(raw: Any) -> ValueType:
    if raw is None:
        return "string"
    if isinstance(raw, bool):
        return "boolean"
    if isinstance(raw, int) and not isinstance(raw, bool):
        return "integer"
    if isinstance(raw, float):
        return "float" if not math.isfinite(raw) or not float(raw).is_integer() else "integer"
    if isinstance(raw, str):
        if _ISO_DATE.match(raw):
            return "date"
        if _LEADING_ZERO_ID.match(raw):
            return "string"
        try:
            Decimal(raw)
            return "decimal" if "." in raw else "integer"
        except InvalidOperation:
            return "string"
    return "string"


def infer_semantic_type(name: str, raw: Any = None, *, value_type: ValueType | None = None) -> SemanticType:
    key = (name or "").strip()
    lower = key.lower()
    if _ID_NAME.search(lower) or (isinstance(raw, str) and _LEADING_ZERO_ID.match(raw)):
        return "identifier"
    if _PCT_NAME.search(lower) or "pct" in lower or lower.endswith("_pct"):
        return "percent"
    if _DATE_NAME.search(lower) or value_type == "date":
        return "date"
    if lower.startswith("is_") or lower.endswith("_flag") or value_type == "boolean":
        return "flag"
    if _CUR_NAME.search(lower):
        return "currency"
    if _QTY_NAME.search(lower) or value_type == "integer" and "count" in lower:
        return "count" if "count" in lower or lower in {"n", "cnt"} else "quantity"
    if value_type in ("integer", "decimal", "float"):
        return "measure"
    if len(key) <= 8 and key.isupper() and key.isalpha():
        return "code"
    return "text" if value_type == "string" or raw is None else "category"


def column_meta(name: str, sample: Any = None) -> dict[str, Any]:
    vt = infer_value_type(sample) if sample is not None else "string"
    # Identifiers with leading zeros must stay strings even when sample is missing
    if _ID_NAME.search(name or ""):
        vt = "string"
        st: SemanticType = "identifier"
    else:
        st = infer_semantic_type(name, sample, value_type=vt)
        if st == "identifier":
            vt = "string"
    meta: dict[str, Any] = {
        "key": name,
        "label": _label(name),
        "value_type": vt,
        "semantic_type": st,
    }
    if st == "percent":
        meta["scale"] = "ratio"
    if st in ("currency", "unit_price"):
        meta["currency"] = None  # only set when the ontology documents one
    return meta


def _label(name: str) -> str:
    return re.sub(r"[_\s]+", " ", (name or "").strip()).strip().title() or "Value"


def column_label(name: str) -> str:
    """Business label of a result column (``AGREEMENT_PROD_NUM`` -> ``Agreement Prod Num``)."""
    return _label(name)


# ------------------------------------------------------------------------------------ shape → blocks


def blocks_from_result(
    *,
    columns: list[str],
    rows: list[list[Any]],
    row_count: int | None = None,
    truncated: bool = False,
    text: str | None = None,
    title: str | None = None,
    session_id: str | None = None,
    request_id: str | None = None,
    result_sets: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Build ordered blocks for one or more result sets. ``text`` (LLM prose) is optional leading content."""
    blocks: list[dict[str, Any]] = []
    if text and text.strip():
        blocks.append({"type": "text", "markdown": text.strip()})

    sets = result_sets if result_sets else [{"columns": columns, "rows": rows, "row_count": row_count,
                                             "truncated": truncated, "title": title}]
    for i, rs in enumerate(sets):
        cols = list(rs.get("columns") or [])
        raw_rows = [list(r) for r in (rs.get("rows") or [])]
        total = int(rs.get("row_count") if rs.get("row_count") is not None else len(raw_rows))
        was_trunc = bool(rs.get("truncated") or truncated)
        label = rs.get("title") or title or (f"Result set {i + 1}" if len(sets) > 1 else None)
        blocks.extend(_shape_blocks(cols, raw_rows, total, was_trunc, title=label,
                                    session_id=session_id, request_id=request_id, set_index=i if len(sets) > 1 else None))

    if truncated and not any(b.get("type") == "notice" and b.get("code") in ("TRUNCATED", "MORE_ROWS")
                             for b in blocks):
        total = row_count if row_count is not None else (len(rows) if rows is not None else 0)
        blocks.append(notice_block(
            "info", "TRUNCATED", "Partial result",
            f"This shows the first {total:,} rows the answer can hold. Narrow the question (for example by "
            "period or customer) to see the rest."))
    if (row_count == 0 or (row_count is None and not rows)) and not result_sets:
        if not any(b.get("type") == "notice" for b in blocks):
            blocks.append(notice_block("warning", "EMPTY", "No rows", "The query returned no rows."))
    return blocks


def _shape_blocks(
    columns: list[str],
    rows: list[list[Any]],
    total_rows: int,
    truncated: bool,
    *,
    title: str | None,
    session_id: str | None,
    request_id: str | None,
    set_index: int | None,
) -> list[dict[str, Any]]:
    n_cols, n_rows = len(columns), len(rows)
    if n_cols == 0:
        return [notice_block("warning", "EMPTY", "No columns", "The result had no columns.")]
    if total_rows == 0 or n_rows == 0:
        return [notice_block("warning", "EMPTY", "No rows", "The query returned no rows.")]

    sample_row = rows[0]
    metas = [column_meta(columns[i], sample_row[i] if i < len(sample_row) else None) for i in range(n_cols)]

    # 1×1 → scalar
    if n_cols == 1 and total_rows == 1:
        m = metas[0]
        return [{
            "type": "scalar",
            "label": title or m["label"],
            "value": value_cell(sample_row[0], value_type=m["value_type"], semantic_type=m["semantic_type"],
                                currency=m.get("currency"), scale=m.get("scale")),
            "value_type": m["value_type"],
            "semantic_type": m["semantic_type"],
            "unit": m.get("unit"),
            "currency": m.get("currency"),
            "as_of": None,
        }]

    # 1 row × many cols → record
    if n_cols > 1 and total_rows == 1:
        fields = []
        for i, m in enumerate(metas):
            cell = sample_row[i] if i < len(sample_row) else None
            fields.append({
                "key": m["key"], "label": m["label"],
                "value": value_cell(cell, value_type=m["value_type"], semantic_type=m["semantic_type"],
                                    currency=m.get("currency"), scale=m.get("scale")),
                "value_type": m["value_type"], "semantic_type": m["semantic_type"],
                **{k: m[k] for k in ("unit", "currency", "precision", "scale", "code_meaning") if k in m},
            })
        return [{"type": "record", "title": title, "fields": fields}]

    # many × 1 → list
    if n_cols == 1 and total_rows > 1:
        m = metas[0]
        items = [
            value_cell(r[0] if r else None, value_type=m["value_type"], semantic_type=m["semantic_type"],
                       currency=m.get("currency"), scale=m.get("scale"))
            for r in rows[:CHAT_LIST_ITEMS]
        ]
        block: dict[str, Any] = {
            "type": "list", "label": title or m["label"], "items": items,
            "total_items": total_rows, "truncated": truncated or total_rows > CHAT_LIST_ITEMS,
        }
        return [block]

    # table
    preview_rows = rows[:CHAT_TABLE_ROWS]
    preview_cols = metas[:CHAT_TABLE_COLS]
    typed_rows = []
    for r in preview_rows:
        typed_rows.append([
            value_cell(r[i] if i < len(r) else None, value_type=metas[i]["value_type"],
                       semantic_type=metas[i]["semantic_type"], currency=metas[i].get("currency"),
                       scale=metas[i].get("scale"))
            for i in range(min(len(metas), CHAT_TABLE_COLS))
        ])
    block = {
        "type": "table",
        "title": title,
        "columns": preview_cols,
        "rows": typed_rows,
        "row_count_shown": len(typed_rows),
        "total_rows": total_rows,
        "truncated": truncated or total_rows > CHAT_TABLE_ROWS or n_cols > CHAT_TABLE_COLS,
        "next_page_url": None,
        "download_urls": None,
    }
    if session_id and request_id:
        base = f"/v1/sessions/{session_id}/results/{request_id}"
        set_q = f"&set={set_index}" if set_index is not None else ""
        block["download_urls"] = {
            "csv": f"{base}/download?format=csv{set_q}",
            "xlsx": f"{base}/download?format=xlsx{set_q}",
        }
        if total_rows > CHAT_TABLE_ROWS:
            block["next_page_url"] = f"{base}?page=2&page_size=50{set_q}"
    out = [block]
    if total_rows > CHAT_TABLE_ROWS:
        out.append(more_rows_offer(total_rows, len(typed_rows), capped=truncated))
    return out


def more_rows_offer(total_rows: int, shown: int, *, capped: bool = False) -> dict[str, Any]:
    """The chat shows a short preview; this offers every row as an Excel file (answered by a plain "yes").
    The message must keep ending with the words in ``followup_routing.FULL_RESULTS_OFFER``."""
    limit = (" That is as many rows as one answer can hold; narrow the question (for example by period or "
             "customer) to see the rest.") if capped else ""
    return notice_block(
        "info", "MORE_ROWS", "More rows available",
        f"This result has {total_rows:,} rows and the chat shows the first {shown}.{limit} "
        f"Would you like all {total_rows:,} rows in Excel?")


def notice_block(level: str, code: str, title: str, message: str) -> dict[str, Any]:
    return {"type": "notice", "level": level, "code": code, "title": title, "message": message}


def text_block(markdown: str) -> dict[str, Any]:
    return {"type": "text", "markdown": markdown}


def clarification_block(question: str, options: list[str] | None = None, *, kind: str | None = None,
                        allow_free_text: bool = True) -> dict[str, Any]:
    return {"type": "clarification", "question": question, "options": list(options or []),
            "allow_free_text": allow_free_text, "kind": kind}


def file_block(info: dict[str, Any]) -> dict[str, Any]:
    return {
        "type": "file",
        "file_id": info["file_id"],
        "format": info.get("format"),
        "file_name": info.get("file_name"),
        "download_url": info.get("download_url") or f"/v1/exports/{info['file_id']}",
        "size_bytes": info.get("size_bytes"),
    }


def make_payload(
    *,
    status: PayloadStatus,
    request_id: str,
    blocks: list[dict[str, Any]],
    as_of: str | None = None,
    grounding_trace: dict[str, Any] | None = None,
    files: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    return {
        "payload_version": PAYLOAD_VERSION,
        "status": status,
        "request_id": request_id,
        "as_of": as_of,
        "blocks": blocks,
        "grounding_trace": grounding_trace,
        "files": list(files or []),
    }


def payload_status_for(turn_status: str) -> PayloadStatus:
    return {
        "answered": "answer",
        "exported": "answer",
        "summarized": "answer",
        "not_documented": "not_documented",
        "needs_input": "clarification",
        "unavailable": "unavailable",
        "failed": "error",
    }.get(turn_status, "error")  # type: ignore[return-value]


def plain_text_from_blocks(blocks: list[dict[str, Any]]) -> str:
    """Back-compat flat string for clients that still read ``answer`` / message ``text``."""
    parts: list[str] = []
    for b in blocks:
        t = b.get("type")
        if t == "text":
            parts.append(str(b.get("markdown") or ""))
        elif t == "scalar":
            label, cell = b.get("label") or "Value", b.get("value") or {}
            parts.append(f"**{label}:** {cell.get('d', NULL_DISPLAY)}")
        elif t == "record":
            if b.get("title"):
                parts.append(f"**{b['title']}**")
            for f in b.get("fields") or []:
                parts.append(f"- {f.get('label')}: {(f.get('value') or {}).get('d', NULL_DISPLAY)}")
        elif t == "list":
            if b.get("label"):
                parts.append(f"**{b['label']}**")
            for item in (b.get("items") or [])[:CHAT_LIST_ITEMS]:
                parts.append(f"- {item.get('d', NULL_DISPLAY)}")
            total = int(b.get("total_items") or 0)
            shown = len(b.get("items") or [])
            if total > shown:
                parts.append(f"- … +{total - shown} more — see Results")
        elif t == "table":
            cols = b.get("columns") or []
            rows = b.get("rows") or []
            total = int(b.get("total_rows") or 0)
            if total > CHAT_TABLE_ROWS or len(cols) > CHAT_TABLE_COLS:
                parts.append(f"{total:,} rows × {len(cols)} columns — see Results")
            elif cols and rows:
                header = " | ".join(c.get("label") or c.get("key") or "" for c in cols)
                sep = " | ".join("---" for _ in cols)
                parts.append(header)
                parts.append(sep)
                for r in rows:
                    parts.append(" | ".join((c or {}).get("d", NULL_DISPLAY) for c in r))
        elif t == "notice":
            title = b.get("title") or ""
            msg = b.get("message") or ""
            parts.append(f"**{title}.** {msg}".strip() if title else msg)
        elif t == "clarification":
            parts.append(str(b.get("question") or "Could you clarify?"))
            if b.get("options"):
                parts.append("Options: " + ", ".join(str(o) for o in b["options"]))
        elif t == "file":
            parts.append(f"Download: {b.get('file_name') or b.get('file_id')} ({b.get('download_url')})")
        elif t == "email":
            parts.append(str(b.get("markdown") or b.get("body_text") or ""))
        else:
            parts.append(f"Unrecognised response type `{t}`.")
    return "\n\n".join(p for p in parts if p).strip()


# ------------------------------------------------------------------------------------ downloads


def result_to_csv(columns: list[str], rows: list[list[Any]]) -> bytes:
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(columns)
    for row in rows:
        writer.writerow(["" if c is None else c for c in row])
    return buf.getvalue().encode("utf-8-sig")


def result_to_xlsx(columns: list[str], rows: list[list[Any]], *, sheet_name: str = "Results") -> bytes:
    """Minimal XLSX (no openpyxl): one sheet, inline strings/numbers."""
    def esc(s: str) -> str:
        return (s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;"))

    def cell_xml(col_idx: int, row_idx: int, value: Any) -> str:
        ref = _xlsx_ref(col_idx, row_idx)
        if value is None:
            return f'<c r="{ref}"/>'
        if isinstance(value, bool):
            return f'<c r="{ref}" t="b"><v>{1 if value else 0}</v></c>'
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            if isinstance(value, float) and not math.isfinite(value):
                return f'<c r="{ref}" t="inlineStr"><is><t>{esc(str(value))}</t></is></c>'
            return f'<c r="{ref}"><v>{value}</v></c>'
        # keep leading-zero ids and decimals as strings
        text = str(value)
        if isinstance(value, str) and re.fullmatch(r"-?\d+(\.\d+)?", text) and not _LEADING_ZERO_ID.match(text):
            return f'<c r="{ref}"><v>{esc(text)}</v></c>'
        return f'<c r="{ref}" t="inlineStr"><is><t>{esc(text)}</t></is></c>'

    sheet_rows = []
    header = "".join(cell_xml(i, 1, c) for i, c in enumerate(columns))
    sheet_rows.append(f'<row r="1">{header}</row>')
    for r_i, row in enumerate(rows, start=2):
        cells = "".join(cell_xml(c_i, r_i, row[c_i] if c_i < len(row) else None) for c_i in range(len(columns)))
        sheet_rows.append(f'<row r="{r_i}">{cells}</row>')
    sheet = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        f'<sheetData>{"".join(sheet_rows)}</sheetData></worksheet>'
    )
    safe_name = esc((sheet_name or "Results")[:31]) or "Results"
    workbook = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        f'<sheets><sheet name="{safe_name}" sheetId="1" r:id="rId1"/></sheets></workbook>'
    )
    content_types = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/xl/workbook.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
        '<Override PartName="/xl/worksheets/sheet1.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        '</Types>'
    )
    rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
        'Target="xl/workbook.xml"/></Relationships>'
    )
    wb_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" '
        'Target="worksheets/sheet1.xml"/></Relationships>'
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", content_types)
        zf.writestr("_rels/.rels", rels)
        zf.writestr("xl/workbook.xml", workbook)
        zf.writestr("xl/_rels/workbook.xml.rels", wb_rels)
        zf.writestr("xl/worksheets/sheet1.xml", sheet)
    return buf.getvalue()


def _xlsx_ref(col_idx: int, row_idx: int) -> str:
    n = col_idx + 1
    letters = ""
    while n:
        n, rem = divmod(n - 1, 26)
        letters = chr(65 + rem) + letters
    return f"{letters}{row_idx}"
