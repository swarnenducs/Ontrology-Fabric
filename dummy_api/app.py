"""Local stand-in for the Gold Layer REST API.

No database, model, or Fabric connection. Responses follow
docs/typed_answer_payload_contract.md so a web client can render every block type.
State lives in memory and resets when the process stops.

Auth is loose on purpose: POST /auth/dev-token issues a token, and any non-empty
Bearer token is accepted. Missing Authorization is 401, same shape as the real API.
"""
from __future__ import annotations

import csv
import io
import json
import os
import random
import threading
import time
import uuid
import zipfile
from datetime import datetime, timezone
from itertools import count
from typing import Any, Iterator

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response, StreamingResponse

AS_OF = "2026-10-18"
BUDGET = 16000
DELAY_S = 0.12

# Messages that match no keyword get a random answer type, so the UI sees a mix
# of screens. DUMMY_RANDOM=0 turns that off (plain text + table every time).
# DUMMY_SEED=<int> makes the random sequence repeatable.
RANDOM_ON = os.getenv("DUMMY_RANDOM", "1").strip().lower() not in ("0", "false", "no", "off")
_rng = random.Random(int(os.environ["DUMMY_SEED"])) if os.getenv("DUMMY_SEED") else random.Random()
# (scenario, weight). Normal answers are weighted higher than failures.
RANDOM_POOL = [
    ("text", 4), ("table", 4), ("revenue", 2), ("scalar", 2), ("record", 2), ("list", 2),
    ("email", 1), ("clarify", 1), ("export", 1), ("not_documented", 1), ("unavailable", 1),
    ("error", 1), ("unknown", 1), ("empty", 1),
]

PRICE_OPTIONS = ["Agreement", "Realized", "List", "Base", "Base-6"]
SQL = (
    "SELECT TOP (500) i.AGREEMENT_PROD_NUM, i.AGREEMENT_DERIVED_EA_AMOUNT "
    "FROM dbo.fact_agreement_item AS i WHERE i.CONDITION_TYPE = 'ZBPR'"
)
TRACE = {
    "objects": ["dbo.fact_agreement_item"],
    "metrics": ["agreement_product_price_per_ea"],
    "formulas": ["AGREEMENT_DERIVED_EA_AMOUNT"],
    "filters": ["CONDITION_TYPE = 'ZBPR'"],
    "joins": [],
    "as_of": AS_OF,
    "row_count": 3,
    "truncated": False,
    "data_mode": "local_mirror",
    "sql": SQL,
    "caveats": [],
}
CALLS = [
    {"seq": 1, "kind": "llm", "name": "INTENT_ROUTER_PROMPT", "duration_ms": 120, "status": "ok"},
    {"seq": 2, "kind": "mcp", "name": "resolve_ontology", "duration_ms": 40, "status": "ok"},
    {"seq": 3, "kind": "llm", "name": "SQL_GENERATION_PROMPT", "duration_ms": 180, "status": "ok"},
    {"seq": 4, "kind": "mcp", "name": "execute_readonly_sql", "duration_ms": 30, "status": "ok"},
    {"seq": 5, "kind": "llm", "name": "ANSWER_SYNTHESIS_PROMPT", "duration_ms": 150, "status": "ok"},
]
STEPS = [
    ("manage_context", "Reading the conversation"),
    ("intent_router", "Understanding the request"),
    ("ground_question", "Finding the documented data"),
    ("generate_sql", "Writing the query"),
    ("execute_sql", "Running the query"),
    ("format_answer", "Writing the answer"),
]

app = FastAPI(title="Gold Layer dummy API", version="0.1.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["X-Dummy-Scenario", "Content-Disposition"],
)

_lock = threading.Lock()
_ids = count(1)
_tokens: dict[str, str] = {}
_sessions: dict[str, dict[str, Any]] = {}
_files: dict[str, dict[str, Any]] = {}
_stop: set[str] = set()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _rid() -> str:
    return f"req_{next(_ids):04d}"


def _cell(v: Any, d: str | None = None) -> dict[str, Any]:
    return {"v": v, "d": d if d is not None else str(v)}


def _api_log(calls: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {"endpoint": f"{c['kind']}/{c['name']}",
         "logs": {k: v for k, v in c.items() if k not in ("kind", "name")}}
        for c in calls
    ]


def _error(status: int, code: str, message: str) -> JSONResponse:
    return JSONResponse(
        {"error": {"code": code, "message": message, "request_id": uuid.uuid4().hex}},
        status_code=status,
    )


def _user(request: Request) -> str | JSONResponse:
    header = request.headers.get("authorization", "")
    token = header.removeprefix("Bearer ").strip() if header.lower().startswith("bearer ") else ""
    if not token:
        return _error(401, "unauthorized", "Send Authorization: Bearer <token>. POST /auth/dev-token issues one.")
    return _tokens.setdefault(token, "ui-dev")


def _session_view(sid: str) -> dict[str, Any]:
    s = _sessions[sid]
    label, text = "none", None
    if s.get("summary"):
        label, text = "final", s["summary"]
    return {
        "session_id": sid,
        "title": s["title"],
        "created_at": s["created_at"],
        "last_activity_at": s["last_activity_at"],
        "turns": len(s["turns"]),
        "summary_label": label,
        "summary_text": text,
    }


def _file_out(f: dict[str, Any]) -> dict[str, Any]:
    return {
        "file_id": f["file_id"],
        "format": f["format"],
        "request_ids": f["request_ids"],
        "file_name": f["file_name"],
        "size_bytes": len(f["content"]),
        "pages": 2,
        "created_at": f["created_at"],
        "download_url": f"/v1/exports/{f['file_id']}",
    }


def _result_urls(sid: str, rid: str) -> dict[str, str]:
    base = f"/v1/sessions/{sid}/results/{rid}"
    return {"csv": f"{base}/download?format=csv", "xlsx": f"{base}/download?format=xlsx"}


def _store_turn(s: dict[str, Any], rid: str, question: str, answer: str | None,
                payload: dict[str, Any] | None, *, columns: list[dict[str, Any]] | None = None,
                rows: list[list[Any]] | None = None, sql: str | None = None, status: str = "answered") -> None:
    s["messages"].append({"id": f"{rid}:q", "role": "user", "text": question, "request_id": rid, "payload": None})
    if answer is not None or payload is not None:
        s["messages"].append({
            "id": f"{rid}:a", "role": "assistant", "text": answer or "", "request_id": rid, "payload": payload,
        })
    calls = list(CALLS)
    s["turns"].append({
        "request_id": rid, "question": question, "answer": answer, "status": status,
        "columns": columns or [], "rows": rows or [], "sql": sql, "calls": calls,
        "latency_ms": 520, "intent": "data_question",
        "log": {"request_id": rid, "api": _api_log(calls), "latency_ms": 520},
    })
    s["last_activity_at"] = _now()
    s["title"] = s["title"] or question[:80]
    s["context_tokens"] = min(BUDGET, s["context_tokens"] + 180)
    s["pending"] = None


def _envelope(status: str, rid: str, blocks: list[dict[str, Any]], *,
              trace: dict[str, Any] | None = None, files: list[dict[str, Any]] | None = None,
              as_of: str | None = AS_OF) -> dict[str, Any]:
    return {
        "payload_version": "1.0",
        "status": status,
        "request_id": rid,
        "as_of": as_of,
        "blocks": blocks,
        "grounding_trace": trace,
        "files": files or [],
    }


def _price_rows() -> tuple[list[dict[str, Any]], list[list[dict[str, Any]]]]:
    columns = [
        {"key": "AGREEMENT_PROD_NUM", "label": "Product #", "value_type": "string", "semantic_type": "identifier"},
        {"key": "AGREEMENT_DERIVED_EA_AMOUNT", "label": "Agreement price", "value_type": "decimal",
         "semantic_type": "currency", "currency": "USD"},
    ]
    raw = [("000000000000100001", "32.12", "32.12"),
           ("000000000000100007", "22.61", "22.61"),
           ("000000000000100010", "208.53", "208.53")]
    rows = [[_cell(a), _cell(b, c)] for a, b, c in raw]
    return columns, rows


def _revenue_rows(n: int = 214) -> tuple[list[dict[str, Any]], list[list[dict[str, Any]]]]:
    columns = [
        {"key": "AGREEMENT_NUM", "label": "Agreement #", "value_type": "string", "semantic_type": "identifier"},
        {"key": "revenue", "label": "Revenue", "value_type": "decimal", "semantic_type": "currency", "currency": "USD"},
    ]
    rows = []
    for i in range(n):
        amount = 1000 + i * 17.35
        rows.append([_cell(f"{i + 1:010d}"), _cell(f"{amount:.6f}", f"{amount:,.2f}")])
    return columns, rows


def _scenario(text: str) -> str:
    q = text.lower()
    if q.strip() in {"yes", "yes, all rows in excel", "give me all the data in excel"}:
        return "excel"
    if "random" in q or "surprise" in q:
        return "random"
    if q.strip() == "text" or "explain" in q or "what does" in q:
        return "text"
    if q.strip() in {"table", "show a table"}:
        return "table"
    if "empty" in q or "no rows" in q:
        return "empty"
    if "heatmap" in q or "unknown block" in q:
        return "unknown"
    if "email" in q:
        return "email"
    if "churn" in q or "not documented" in q or "galaxy" in q:
        return "not_documented"
    if "unavailable" in q or "margin accretive" in q:
        return "unavailable"
    if "fail" in q or q.strip() == "error":
        return "error"
    if "pdf" in q or "powerpoint" in q or "pptx" in q or "deck" in q:
        return "export"
    if "price" in q:
        return "clarify"
    if "how many" in q or "count" in q:
        return "scalar"
    if "rebate" in q or "record" in q:
        return "record"
    if "list the products" in q or q.strip() == "products":
        return "list"
    if "revenue" in q or "chart" in q:
        return "revenue"
    return "random" if RANDOM_ON else "table"


def _pick(text: str) -> str:
    """Resolve a message to a concrete scenario, rolling the dice for 'random'."""
    kind = _scenario(text)
    if kind != "random":
        return kind
    names, weights = zip(*RANDOM_POOL)
    return _rng.choices(names, weights=weights, k=1)[0]


def _answer_for(sid: str, question: str, *, kind: str | None = None) -> tuple[str, dict[str, Any]]:
    """Return (sse event name, event body). Stores the turn."""
    s = _sessions[sid]
    kind = kind or _pick(question)
    rid = _rid()

    if kind == "text":
        answer = (
            "An **agreement price** is the contracted per-each price on a pricing agreement "
            "(condition type `ZBPR`). It is stored in `AGREEMENT_DERIVED_EA_AMOUNT` on "
            "`dbo.fact_agreement_item`.\n\n"
            "- *Realized* price is what was actually invoiced.\n"
            "- *List* price is the catalogue price before any agreement.\n\n"
            "Ask for a specific agreement number to see its prices."
        )
        payload = _envelope("answer", rid, [{"type": "text", "markdown": answer}], trace=None, as_of=AS_OF)
        _store_turn(s, rid, question, answer, payload)
        return "answer", _sse_answer(rid, "answered", answer, payload)

    if kind == "empty":
        answer = "No rows matched agreement 0000099999 as of 2026-10-18."
        payload = _envelope("answer", rid, [
            {"type": "text", "markdown": answer},
            {"type": "notice", "level": "warning", "code": "EMPTY_RESULT", "title": "No data",
             "message": "The query ran but returned no rows. Check the agreement number or date."},
        ], trace={**TRACE, "row_count": 0})
        _store_turn(s, rid, question, answer, payload, sql=SQL)
        return "answer", _sse_answer(rid, "answered", answer, payload)

    if kind == "excel":
        earlier = next((t for t in reversed(s["turns"]) if t.get("rows")), None)
        columns, rows = ([], []) if earlier else _price_rows()
        n = len(earlier["rows"] if earlier else rows)
        src = earlier["request_id"] if earlier else rid
        answer = f"Here are all {n} rows as an Excel file."
        block = {
            "type": "file", "source": "result", "file_id": src, "request_id": src, "format": "xlsx",
            "file_name": f"results-{src}.xlsx", "row_count": n, "size_bytes": None,
            "download_url": f"/v1/sessions/{sid}/results/{src}/download?format=xlsx",
        }
        payload = _envelope("answer", rid, [
            {"type": "text", "markdown": answer}, block,
        ], trace=None, as_of=AS_OF)
        _store_turn(s, rid, question, answer, payload, columns=columns, rows=rows)
        return "answer", _sse_answer(rid, "answered", answer, payload)

    if kind == "clarify":
        question_text = 'By "price" do you mean agreement, realized, list, base or Base-6 price?'
        payload = _envelope("clarification", rid, [{
            "type": "clarification", "kind": "ambiguity_resolution", "question": question_text,
            "options": PRICE_OPTIONS, "allow_free_text": True,
        }], trace=None, as_of=None)
        s["messages"].append({"id": f"{rid}:q", "role": "user", "text": question, "request_id": rid, "payload": None})
        s["messages"].append({
            "id": f"{rid}:a", "role": "assistant", "text": question_text, "request_id": rid, "payload": payload,
        })
        s["pending"] = {"request_id": rid, "question": question, "prompt": question_text}
        s["title"] = s["title"] or question[:80]
        s["last_activity_at"] = _now()
        return "clarification", {
            "request_id": rid,
            "question": {"kind": "ambiguity_resolution", "question": question_text,
                         "options": PRICE_OPTIONS, "request_id": rid},
            "payload": payload, "calls": CALLS[:2], "api": _api_log(CALLS[:2]),
            "log": {"request_id": rid, "api": _api_log(CALLS[:2])},
        }

    if kind == "not_documented":
        message = ("This isn't documented in the Gold Layer ontology: no metric for 'churn'. "
                   "It's been logged for the data team.")
        payload = _envelope("not_documented", rid, [{
            "type": "notice", "level": "warning", "code": "NOT_DOCUMENTED",
            "title": "Not documented", "message": message,
        }], trace=None, as_of=None)
        _store_turn(s, rid, question, message, payload, status="not_documented")
        return "not_documented", {
            "request_id": rid, "message": message, "payload": payload,
            "calls": CALLS[:2], "api": _api_log(CALLS[:2]), "log": {"request_id": rid},
        }

    if kind in ("error", "unavailable"):
        code = "unavailable" if kind == "unavailable" else "failed"
        message = ("UNAVAILABLE_LOCALLY: that procedure runs only against Fabric."
                   if kind == "unavailable" else "The data service is not reachable right now.")
        payload = _envelope("unavailable" if kind == "unavailable" else "error", rid, [{
            "type": "notice", "level": "info" if kind == "unavailable" else "error",
            "code": "UNAVAILABLE_LOCALLY" if kind == "unavailable" else "FAILED",
            "title": "Can't run that here" if kind == "unavailable" else "Something went wrong",
            "message": message,
        }], trace=None, as_of=None)
        _store_turn(s, rid, question, message, payload, status=code)
        return "error", {
            "code": code, "message": message, "request_id": rid, "payload": payload,
            "calls": CALLS[:2], "api": _api_log(CALLS[:2]), "log": {"request_id": rid},
        }

    if kind == "export":
        fmt = "pptx" if "ppt" in question.lower() or "deck" in question.lower() or "powerpoint" in question.lower() else "pdf"
        f = _make_file(sid, fmt, [])
        answer = f"Your {fmt.upper()} report is ready."
        file_block = {
            "type": "file", "file_id": f["file_id"], "format": fmt, "file_name": f["file_name"],
            "download_url": f"/v1/exports/{f['file_id']}", "size_bytes": len(f["content"]),
        }
        payload = _envelope("answer", rid, [
            {"type": "text", "markdown": answer}, file_block,
        ], files=[_file_out(f)], trace=None)
        _store_turn(s, rid, question, answer, payload, status="exported")
        body = _sse_answer(rid, "exported", answer, payload)
        body["files"] = [_file_out(f)]
        return "answer", body

    if kind == "scalar":
        answer = "There are 1,284 current agreements as of 2026-10-18."
        payload = _envelope("answer", rid, [{
            "type": "scalar", "label": "Current agreements",
            "value": _cell("1284", "1,284"), "value_type": "integer", "semantic_type": "count",
            "unit": None, "currency": None, "as_of": AS_OF,
        }], trace={**TRACE, "objects": ["dbo.dim_agreement"], "metrics": ["current_agreement_count"],
                   "row_count": 1, "sql": "SELECT COUNT(*) AS n FROM dbo.dim_agreement WHERE status = 'CURRENT'"})
        cols = [{"key": "n", "label": "Current agreements", "value_type": "integer", "semantic_type": "count"}]
        _store_turn(s, rid, question, answer, payload, columns=cols, rows=[[_cell("1284", "1,284")]],
                    sql=payload["grounding_trace"]["sql"])
        return "answer", _sse_answer(rid, "answered", answer, payload)

    if kind == "record":
        answer = "Agreement 0000012345 rebates and fees as of 2026-10-18."
        payload = _envelope("answer", rid, [
            {"type": "text", "markdown": answer},
            {"type": "record", "title": "Agreement 0000012345", "fields": [
                {"key": "rebate_pct", "label": "Rebate %", "value": _cell("0.153", "15.3%"),
                 "value_type": "decimal", "semantic_type": "percent", "precision": 18, "scale": "percent"},
                {"key": "admin_fee_pct", "label": "Admin fee %", "value": _cell("0.025", "2.5%"),
                 "value_type": "decimal", "semantic_type": "percent", "scale": "percent"},
            ]},
        ])
        _store_turn(s, rid, question, answer, payload)
        return "answer", _sse_answer(rid, "answered", answer, payload)

    if kind == "list":
        items = [_cell(f"PROD-{i:03d}") for i in range(1, 6)]
        answer = "Five products are on the agreement."
        payload = _envelope("answer", rid, [
            {"type": "text", "markdown": answer},
            {"type": "list", "label": "Products", "items": items, "total_items": 5, "truncated": False},
        ])
        cols = [{"key": "product", "label": "Product", "value_type": "string", "semantic_type": "identifier"}]
        _store_turn(s, rid, question, answer, payload, columns=cols, rows=[[item] for item in items])
        return "answer", _sse_answer(rid, "answered", answer, payload)

    if kind == "unknown":
        answer = "The answer includes a block this client may not know yet."
        payload = _envelope("answer", rid, [
            {"type": "text", "markdown": answer},
            {"type": "heatmap", "title": "Not a real block", "note": "Render this as the unknown-type fallback."},
        ])
        _store_turn(s, rid, question, answer, payload)
        return "answer", _sse_answer(rid, "answered", answer, payload)

    if kind == "email":
        subject = "Agreement 0000012345: agreement prices as of 2026-10-18"
        body = ("Hi team,\n\nThree products are priced on agreement 0000012345. "
                "The highest agreement price is 208.53.\n\nBest regards,\n[Your name]")
        answer = "Draft email for the sales team. Nothing was sent."
        payload = _envelope("answer", rid, [
            {"type": "text", "markdown": answer},
            {"type": "email", "subject": subject, "to": "sales team", "body_text": body,
             "markdown": f"**Subject:** {subject}\n\n{body}"},
        ])
        _store_turn(s, rid, question, answer, payload)
        return "answer", _sse_answer(rid, "answered", answer, payload)

    if kind == "revenue":
        columns, rows = _revenue_rows()
        shown = rows[:10]
        answer = "Revenue over the 12 months to 2026-10-18 by agreement:"
        table = {
            "type": "table", "id": "blk_table_1", "title": "Revenue by agreement",
            "columns": columns, "rows": shown, "row_count_shown": len(shown), "total_rows": len(rows),
            "truncated": True,
            "next_page_url": f"/v1/sessions/{sid}/results/{rid}?page=2&page_size=50",
            "download_urls": _result_urls(sid, rid),
        }
        payload = _envelope("answer", rid, [
            {"type": "text", "markdown": answer},
            table,
            {"type": "chart", "chart_type": "bar", "title": "Revenue by agreement",
             "x_key": "AGREEMENT_NUM", "y_keys": ["revenue"], "source_table_block_id": "blk_table_1"},
            {"type": "notice", "level": "info", "code": "MORE_ROWS", "title": "More rows available",
             "message": f"This result has {len(rows)} rows and the chat shows the first 10. "
                        f"Would you like all {len(rows)} rows in Excel?"},
        ], trace={**TRACE, "metrics": ["last_12_months_revenue"], "row_count": len(rows), "truncated": True})
        _store_turn(s, rid, question, answer, payload, columns=columns, rows=rows, sql=SQL)
        return "answer", _sse_answer(rid, "answered", answer, payload)

    columns, rows = _price_rows()
    answer = "3 products are priced on agreement 0000012345."
    payload = _envelope("answer", rid, [
        {"type": "text", "markdown": answer},
        {"type": "table", "title": "Agreement prices", "columns": columns, "rows": rows,
         "row_count_shown": len(rows), "total_rows": len(rows), "truncated": False,
         "download_urls": _result_urls(sid, rid)},
    ], trace=TRACE)
    _store_turn(s, rid, question, answer, payload, columns=columns, rows=rows, sql=SQL)
    return "answer", _sse_answer(rid, "answered", answer, payload)


def _sse_answer(rid: str, status: str, answer: str, payload: dict[str, Any]) -> dict[str, Any]:
    return {
        "request_id": rid, "status": status, "answer": answer,
        "payload_version": "1.0", "blocks": payload["blocks"], "as_of": payload["as_of"],
        "payload": payload, "trace": payload.get("grounding_trace"), "files": [],
        "calls": CALLS, "api": _api_log(CALLS), "log": {"request_id": rid, "api": _api_log(CALLS), "latency_ms": 520},
    }


def _make_file(sid: str, fmt: str, request_ids: list[str]) -> dict[str, Any]:
    fid = str(uuid.uuid4())
    content = b"%PDF-1.4 dummy report\n" if fmt == "pdf" else b"PK\x03\x04 dummy deck"
    row = {
        "file_id": fid, "format": fmt, "session_id": sid, "request_ids": request_ids,
        "file_name": f"Session_Results_{AS_OF}.{fmt}", "content": content, "created_at": _now(),
    }
    _files[fid] = row
    _sessions[sid]["files"].append(fid)
    return row


def _xlsx(headers: list[str], rows: list[list[Any]]) -> bytes:
    def col(n: int) -> str:
        name = ""
        while n:
            n, rem = divmod(n - 1, 26)
            name = chr(65 + rem) + name
        return name

    def cell(ref: str, value: Any) -> str:
        text = "" if value is None else str(value)
        escaped = (text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"))
        return f'<c r="{ref}" t="inlineStr"><is><t>{escaped}</t></is></c>'

    sheet_rows = []
    for r_i, row in enumerate([headers, *rows], start=1):
        bits = "".join(cell(f"{col(c_i)}{r_i}", value) for c_i, value in enumerate(row, start=1))
        sheet_rows.append(f'<row r="{r_i}">{bits}</row>')
    sheet = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        f'<sheetData>{"".join(sheet_rows)}</sheetData></worksheet>'
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml",
                   '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                   '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                   '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
                   '<Default Extension="xml" ContentType="application/xml"/>'
                   '<Override PartName="/xl/workbook.xml" '
                   'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
                   '<Override PartName="/xl/worksheets/sheet1.xml" '
                   'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
                   '</Types>')
        z.writestr("_rels/.rels",
                   '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                   '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                   '<Relationship Id="rId1" '
                   'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
                   'Target="xl/workbook.xml"/></Relationships>')
        z.writestr("xl/workbook.xml",
                   '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                   '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
                   'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
                   '<sheets><sheet name="Results" sheetId="1" r:id="rId1"/></sheets></workbook>')
        z.writestr("xl/_rels/workbook.xml.rels",
                   '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                   '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                   '<Relationship Id="rId1" '
                   'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" '
                   'Target="worksheets/sheet1.xml"/></Relationships>')
        z.writestr("xl/worksheets/sheet1.xml", sheet)
    return buf.getvalue()


def _owned(sid: str) -> dict[str, Any] | None:
    s = _sessions.get(sid)
    if s is None or s.get("deleted"):
        return None
    return s


def _sse(events: list[tuple[str, dict[str, Any]]]) -> Iterator[str]:
    for name, data in events:
        yield f"event: {name}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"
        time.sleep(DELAY_S)


def _stream(sid: str, events: list[tuple[str, dict[str, Any]]], scenario: str | None = None) -> StreamingResponse:
    def body() -> Iterator[str]:
        for chunk in _sse(events):
            if sid in _stop:
                _stop.discard(sid)
                rid = events[-1][1].get("request_id")
                yield f"event: done\ndata: {json.dumps({'request_id': rid, 'status': 'cancelled'})}\n\n"
                return
            yield chunk
    headers = {"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}
    if scenario:
        headers["X-Dummy-Scenario"] = scenario
    return StreamingResponse(body(), media_type="text/event-stream", headers=headers)


def _seed() -> None:
    sid = "sess_demo"
    _sessions[sid] = {
        "title": "Agreement prices", "created_at": _now(), "last_activity_at": _now(),
        "messages": [], "turns": [], "files": [], "pending": None, "summary": None,
        "context_tokens": 420, "deleted": False,
    }
    _answer_for(sid, "Show the priced products on agreement 0000012345", kind="table")


_seed()


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/ready")
def ready() -> dict[str, str]:
    return {"status": "ready"}


@app.get("/dummy/scenarios")
def scenarios() -> dict[str, Any]:
    return {
        "base_url": "http://127.0.0.1:8090",
        "auth": "POST /auth/dev-token {\"user_id\":\"ui-dev\"} then Authorization: Bearer <access_token>",
        "say_this": {
            "anything else": ("RANDOM answer type each time (text, table, chart, scalar, record, list, "
                              "email, clarification, file, notices, unknown block). "
                              "DUMMY_RANDOM=0 makes it text + 3-row table."),
            "random / surprise me": "random answer type, even when DUMMY_RANDOM=0",
            "text / explain ...": "plain text answer only (markdown)",
            "show a table": "text + 3-row table",
            "empty / no rows": "text + EMPTY_RESULT warning notice",
            "how many agreements": "scalar metric card",
            "rebate on agreement 0000012345": "record",
            "list the products": "list",
            "revenue by agreement": "table (10 of 214) + bar chart + MORE_ROWS notice",
            "yes": "Excel file for the previous result (say this after a revenue answer)",
            "what is the price of SKU 100001": "clarification; reply with POST .../resume {\"answer\":\"Agreement\"}",
            "draft an email to the sales team": "email card",
            "export a pdf": "downloadable PDF (pptx if the text says powerpoint)",
            "what is churn": "not documented notice",
            "margin accretive": "unavailable notice",
            "fail this": "error notice",
            "show a heatmap": "unknown block type, for the fallback renderer",
        },
    }


@app.post("/auth/dev-token")
async def dev_token(request: Request) -> dict[str, Any]:
    body = await request.json() if await _has_body(request) else {}
    user = str(body.get("user_id") or "ui-dev")
    token = f"dev-{uuid.uuid4().hex}"
    _tokens[token] = user
    return {"access_token": token, "token_type": "Bearer", "expires_in": int(body.get("ttl_s") or 3600)}


async def _has_body(request: Request) -> bool:
    return bool(request.headers.get("content-length", "0") not in ("0", ""))


@app.get("/v1/me")
def me(request: Request) -> Any:
    user = _user(request)
    if isinstance(user, JSONResponse):
        return user
    return {
        "user_id": user, "roles": [], "environment": "local",
        "features": {"procedures_available": False, "exports": ["pptx", "pdf"], "data_mode": "local_mirror"},
    }


@app.get("/v1/sessions")
def list_sessions(request: Request, q: str | None = None, page: int = 1, page_size: int = 20) -> Any:
    user = _user(request)
    if isinstance(user, JSONResponse):
        return user
    items = [sid for sid, s in _sessions.items() if not s.get("deleted")]
    if q:
        needle = q.lower()
        items = [sid for sid in items if needle in (_sessions[sid]["title"] or "").lower()]
    items.sort(key=lambda sid: _sessions[sid]["last_activity_at"], reverse=True)
    start = (page - 1) * page_size
    chunk = items[start:start + page_size + 1]
    return {"items": [_session_view(sid) for sid in chunk[:page_size]],
            "page": page, "page_size": page_size, "has_more": len(chunk) > page_size}


@app.post("/v1/sessions", status_code=201)
async def create_session(request: Request) -> Any:
    user = _user(request)
    if isinstance(user, JSONResponse):
        return user
    body = await request.json() if await _has_body(request) else {}
    sid = f"sess_{next(_ids):04d}"
    _sessions[sid] = {
        "title": body.get("title"), "created_at": _now(), "last_activity_at": _now(),
        "messages": [], "turns": [], "files": [], "pending": None, "summary": None,
        "context_tokens": 0, "deleted": False, "user": user,
    }
    return JSONResponse(_session_view(sid), status_code=201)


@app.get("/v1/sessions/{session_id}")
def get_session(session_id: str, request: Request) -> Any:
    user = _user(request)
    if isinstance(user, JSONResponse):
        return user
    s = _owned(session_id)
    if s is None:
        return _error(404, "not_found", "Not found.")
    return {
        **_session_view(session_id),
        "objects_used": ["dbo.fact_agreement_item"] if s["turns"] else [],
        "files": [_file_out(_files[fid]) for fid in s["files"]],
        "summary_status": "done" if s.get("summary") else None,
        "summary_covered_through": s["turns"][-1]["request_id"] if s.get("summary") and s["turns"] else None,
        "last_snapshot_at": None,
    }


@app.delete("/v1/sessions/{session_id}", status_code=204)
def delete_session(session_id: str, request: Request) -> Response:
    user = _user(request)
    if isinstance(user, JSONResponse):
        return user
    s = _owned(session_id)
    if s is None:
        return _error(404, "not_found", "Not found.")
    s["deleted"] = True
    return Response(status_code=204)


@app.get("/v1/sessions/{session_id}/messages")
def messages(session_id: str, request: Request) -> Any:
    user = _user(request)
    if isinstance(user, JSONResponse):
        return user
    s = _owned(session_id)
    if s is None:
        return _error(404, "not_found", "Not found.")
    pending = None
    if s.get("pending"):
        pending = {"kind": "ambiguity_resolution", "question": s["pending"]["prompt"],
                   "options": PRICE_OPTIONS, "request_id": s["pending"]["request_id"]}
    return {"messages": s["messages"], "running_summary": s.get("summary"), "pending": pending}


@app.post("/v1/sessions/{session_id}/messages")
async def send_message(session_id: str, request: Request) -> Response:
    user = _user(request)
    if isinstance(user, JSONResponse):
        return user
    s = _owned(session_id)
    if s is None:
        return _error(404, "not_found", "Not found.")
    body = await request.json()
    text = str(body.get("text") or "").strip()
    if not text:
        return _error(422, "invalid_body", "text is required.")
    with _lock:
        kind = _pick(text)
        event, data = _answer_for(session_id, text, kind=kind)
    rid = data.get("request_id")
    events = [("progress", {"step": step, "label": label}) for step, label in STEPS]
    events += [(event, data), ("done", {"request_id": rid, "status": _done_status(event, data),
                                         "context_tokens": _sessions[session_id]["context_tokens"]})]
    print(f"[dummy] {session_id} {rid} {text!r} -> {kind}", flush=True)
    return _stream(session_id, events, scenario=kind)


def _done_status(event: str, data: dict[str, Any]) -> str:
    if event == "answer":
        return str(data.get("status") or "answered")
    if event == "clarification":
        return "needs_input"
    if event == "not_documented":
        return "not_documented"
    return str(data.get("code") or "failed")


@app.post("/v1/sessions/{session_id}/resume")
async def resume(session_id: str, request: Request) -> Response:
    user = _user(request)
    if isinstance(user, JSONResponse):
        return user
    s = _owned(session_id)
    if s is None:
        return _error(404, "not_found", "Not found.")
    if not s.get("pending"):
        return _error(409, "nothing_to_resume", "This session is not waiting for an answer.")
    body = await request.json()
    answer = str(body.get("answer") or "").strip()
    if not answer:
        return _error(422, "invalid_body", "answer is required.")
    pending = s["pending"]
    with _lock:
        s["pending"] = None
        event, data = _answer_for(session_id, f"{pending['question']} ({answer})", kind="table")
    events = [("progress", {"step": step, "label": label}) for step, label in STEPS]
    events += [(event, data), ("done", {"request_id": data.get("request_id"), "status": "answered",
                                         "context_tokens": s["context_tokens"]})]
    return _stream(session_id, events)


@app.post("/v1/sessions/{session_id}/stop")
def stop(session_id: str, request: Request) -> Any:
    user = _user(request)
    if isinstance(user, JSONResponse):
        return user
    if _owned(session_id) is None:
        return _error(404, "not_found", "Not found.")
    _stop.add(session_id)
    return {"stopped": True}


@app.get("/v1/sessions/{session_id}/turns/{request_id}")
def turn(session_id: str, request_id: str, request: Request) -> Any:
    user = _user(request)
    if isinstance(user, JSONResponse):
        return user
    s = _owned(session_id)
    if s is None:
        return _error(404, "not_found", "Not found.")
    row = next((t for t in s["turns"] if t["request_id"] == request_id), None)
    if row is None:
        return _error(404, "not_found", "Not found.")
    return {
        "request_id": request_id, "question": row["question"], "answer": row.get("answer"),
        "intent": row.get("intent"), "status": row.get("status"), "latency_ms": row.get("latency_ms"),
        "calls": row.get("calls") or [], "api": (row.get("log") or {}).get("api") or [],
        "log": row.get("log") or {},
    }


@app.get("/v1/sessions/{session_id}/results/{request_id}")
def result(session_id: str, request_id: str, request: Request, page: int = 1, page_size: int = 50,
           limit: int | None = None) -> Any:
    user = _user(request)
    if isinstance(user, JSONResponse):
        return user
    s = _owned(session_id)
    if s is None:
        return _error(404, "not_found", "Not found.")
    row = next((t for t in s["turns"] if t["request_id"] == request_id), None)
    if row is None or not row.get("columns"):
        return _error(404, "not_found", "This turn has no result table.")
    size = limit if limit is not None else page_size
    start = (page - 1) * size
    page_rows = row["rows"][start:start + size]
    flat_rows = [[c["v"] for c in r] for r in page_rows]
    more = start + size < len(row["rows"])
    return {
        "request_id": request_id,
        "columns": [c["key"] for c in row["columns"]],
        "column_meta": [
            {"key": c["key"], "label": c["label"], "value_type": c.get("value_type", "string"),
             "semantic_type": c.get("semantic_type", "text"), "unit": c.get("unit"),
             "currency": c.get("currency"), "precision": c.get("precision"), "scale": c.get("scale"),
             "code_meaning": None}
            for c in row["columns"]
        ],
        "rows": flat_rows,
        "row_count": len(row["rows"]),
        "truncated": False,
        "shown": len(flat_rows),
        "page": page,
        "page_size": size,
        "next_page_url": (f"/v1/sessions/{session_id}/results/{request_id}?page={page + 1}&page_size={size}"
                          if more else None),
        "download_urls": _result_urls(session_id, request_id),
        "sql": row.get("sql"),
        "as_of": AS_OF,
        "data_through": AS_OF,
        "data_mode": "local_mirror",
    }


@app.get("/v1/sessions/{session_id}/results/{request_id}/download")
def download_result(session_id: str, request_id: str, request: Request, format: str = "csv") -> Response:
    user = _user(request)
    if isinstance(user, JSONResponse):
        return user
    s = _owned(session_id)
    if s is None:
        return _error(404, "not_found", "Not found.")
    row = next((t for t in s["turns"] if t["request_id"] == request_id), None)
    if row is None or not row.get("columns"):
        return _error(404, "not_found", "This turn has no result table.")
    headers = [c["label"] for c in row["columns"]]
    values = [[c["d"] for c in r] for r in row["rows"]]
    if format == "xlsx":
        data = _xlsx(headers, values)
        media = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        name = f"results-{request_id}.xlsx"
    else:
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(headers)
        writer.writerows(values)
        data = buf.getvalue().encode()
        media = "text/csv"
        name = f"results-{request_id}.csv"
    return Response(data, media_type=media, headers={"Content-Disposition": f'attachment; filename="{name}"'})


@app.get("/v1/sessions/{session_id}/context")
def context(session_id: str, request: Request) -> Any:
    user = _user(request)
    if isinstance(user, JSONResponse):
        return user
    s = _owned(session_id)
    if s is None:
        return _error(404, "not_found", "Not found.")
    return {
        "context_tokens": s["context_tokens"], "budget_tokens": BUDGET, "compact_at_tokens": 12000,
        "compaction_count": 0, "compaction_failed": False, "last_snapshot_at": None,
    }


@app.post("/v1/sessions/{session_id}/end")
def end_session(session_id: str, request: Request) -> Any:
    user = _user(request)
    if isinstance(user, JSONResponse):
        return user
    s = _owned(session_id)
    if s is None:
        return _error(404, "not_found", "Not found.")
    if not s["turns"]:
        return {"session_id": session_id, "status": "empty", "summary_text": None,
                "covered_through_request_id": None, "trigger": "end", "attempts": 0}
    s["summary"] = "The user asked about agreement prices and revenue on the Gold Layer."
    return {
        "session_id": session_id, "status": "done", "summary_text": s["summary"],
        "covered_through_request_id": s["turns"][-1]["request_id"], "trigger": "end", "attempts": 1,
    }


@app.post("/v1/sessions/{session_id}/exports", status_code=201)
async def create_export(session_id: str, request: Request) -> Any:
    user = _user(request)
    if isinstance(user, JSONResponse):
        return user
    s = _owned(session_id)
    if s is None:
        return _error(404, "not_found", "Not found.")
    body = await request.json()
    fmt = body.get("format")
    if fmt not in ("pdf", "pptx"):
        return _error(422, "invalid_body", "format must be pdf or pptx.")
    ids = body.get("request_ids") or [t["request_id"] for t in s["turns"]][-1:]
    if not ids:
        return _error(409, "export_not_possible", "There is nothing to export yet.")
    f = _make_file(session_id, fmt, list(ids))
    rid = _rid()
    return JSONResponse({"request_id": rid, "message": f"Your {fmt.upper()} report is ready.",
                         "files": [_file_out(f)]}, status_code=201)


@app.get("/v1/exports/{file_id}")
def download_export(file_id: str, request: Request) -> Response:
    user = _user(request)
    if isinstance(user, JSONResponse):
        return user
    f = _files.get(file_id)
    if f is None or _owned(f["session_id"]) is None:
        return _error(404, "not_found", "Not found.")
    media = ("application/pdf" if f["format"] == "pdf"
             else "application/vnd.openxmlformats-officedocument.presentationml.presentation")
    name = f"report-{file_id[:8]}.{f['format']}"
    return Response(f["content"], media_type=media, headers={"Content-Disposition": f'attachment; filename="{name}"'})


@app.post("/v1/sessions/{session_id}/feedback", status_code=201)
async def feedback(session_id: str, request: Request) -> Any:
    user = _user(request)
    if isinstance(user, JSONResponse):
        return user
    if _owned(session_id) is None:
        return _error(404, "not_found", "Not found.")
    body = await request.json()
    if body.get("rating") not in (1, -1):
        return _error(422, "invalid_body", "rating must be 1 or -1.")
    return JSONResponse({"request_id": body.get("request_id"), "rating": body["rating"],
                         "comment": body.get("comment")}, status_code=201)
