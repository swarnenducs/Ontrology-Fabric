"""An in-memory stand-in for the REST API, as an ``httpx.MockTransport``.

The UI shares no code with the API, so this fake is checked against the API's own contract: every JSON reply
must validate against ``tests/fixtures/api/openapi.json`` (a copy of ``api/openapi.json``, kept current by
``system_tests/test_contract_fixtures.py``) and every streamed event against its ``x-sse-events`` schema.

Scripted behaviour by question text:
* "price of SKU"  -> clarification (agreement / realized / list price), resumed into an answer
* "churn"         -> not_documented
* "margin accretive" -> error with UNAVAILABLE_LOCALLY
* "boom"          -> error (failed)
* anything else   -> answer with 3 rows and a grounding trace
"""
from __future__ import annotations

import itertools
import json
import re
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx
from jsonschema import Draft202012Validator

SPEC = json.loads((Path(__file__).resolve().parents[1] / "fixtures" / "api" / "openapi.json").read_text("utf-8"))
COLUMNS = ["AGREEMENT_PROD_NUM", "AGREEMENT_DERIVED_EA_AMOUNT"]
ROWS = [["000000000000100001", 32.12], ["000000000000100007", 22.61], ["000000000000100010", 208.53]]
SQL = "SELECT TOP (500) i.AGREEMENT_PROD_NUM, i.AGREEMENT_DERIVED_EA_AMOUNT FROM dbo.fact_agreement_item AS i"
OPTIONS = ["agreement price", "realized price or ASP", "list price"]
PDF = b"%PDF-1.7 fake report"
PPTX = b"PK\x03\x04 fake deck"


def _validator(ref: dict[str, Any]) -> Draft202012Validator:
    return Draft202012Validator({**ref, "components": SPEC["components"]})


def _routes() -> list[tuple[str, re.Pattern[str], str]]:
    out = []
    for template, ops in SPEC["paths"].items():
        pattern = re.compile("^" + re.sub(r"\{[^}]+\}", r"[^/]+", template) + "$")
        out += [(m.upper(), pattern, template) for m in ops]
    return out


ROUTES = _routes()
EVENT_VALIDATORS = {e: _validator(ref) for e, ref in SPEC["x-sse-events"].items()}


def contract_errors(method: str, path: str, status: int, body: Any) -> list[str]:
    """Why ``body`` breaks the API contract for this route and status (empty when it fits)."""
    if status >= 400:
        err = body.get("error") if isinstance(body, dict) else None
        ok = isinstance(err, dict) and set(err) == {"code", "message", "request_id"} and list(body) == ["error"]
        return [] if ok else [f"error body is not the standard shape: {body}"]
    template = next((t for m, p, t in ROUTES if m == method and p.match(path)), None)
    if template is None:
        return [f"{method} {path} is not in the API contract"]
    response = SPEC["paths"][template][method.lower()]["responses"].get(str(status))
    if response is None:
        return [f"{method} {template} does not document status {status}"]
    schema = (response.get("content") or {}).get("application/json", {}).get("schema")
    if schema is None:
        return []
    return [e.message for e in _validator(schema).iter_errors(body)]


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class FakeApi:
    def __init__(self, *, environment: str = "local", tokens_per_compaction: int = 10_000) -> None:
        self.stops: list[str] = []  # sessions a Stop was sent for
        self.environment = environment
        self.tokens: dict[str, str] = {}  # token -> user
        self.sessions: dict[str, dict[str, Any]] = {}
        self.files: dict[str, dict[str, Any]] = {}
        self.feedback: list[dict[str, Any]] = []
        self.calls: list[tuple[str, str]] = []
        self.violations: list[str] = []
        self.downloads: list[tuple[str, str]] = []  # (request_id, format) of result downloads
        self.tokens_per_compaction = tokens_per_compaction
        self._ids = itertools.count(1)

    # ------------------------------------------------------------------ test helpers
    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handle)

    def expire_tokens(self) -> None:
        self.tokens.clear()

    def accept(self, token: str, user: str) -> None:
        self.tokens[token] = user

    def session_of(self, user: str, **values: Any) -> str:
        sid = uuid.uuid4().hex
        self.sessions[sid] = {"user": user, "title": values.get("title"), "created_at": values.get("at", _now()),
                              "last_activity_at": values.get("at", _now()), "turns": [], "messages": [],
                              "pending": None, "summary": values.get("summary"), "snapshot": values.get("snapshot"),
                              "summary_pending": values.get("summary_pending", False), "files": [],
                              "context_tokens": 0, "compactions": 0, "deleted": False}
        for q in values.get("questions", []):
            self._answer(sid, q)
        if "at" in values:  # seeded history keeps its date
            self.sessions[sid]["last_activity_at"] = values["at"]
        return sid

    # ------------------------------------------------------------------ plumbing
    def _json(self, request: httpx.Request, status: int, body: Any, headers: dict[str, str] | None = None):
        self.violations += [f"{request.method} {request.url.path}: {e}"
                            for e in contract_errors(request.method, request.url.path, status, body)]
        return httpx.Response(status, json=body, headers=headers)

    def _error(self, request: httpx.Request, status: int, code: str, message: str) -> httpx.Response:
        return self._json(request, status, {"error": {"code": code, "message": message,
                                                      "request_id": uuid.uuid4().hex}})

    def _sse(self, request: httpx.Request, events: list[tuple[str, dict[str, Any]]]) -> httpx.Response:
        text = ""
        for name, data in events:
            self.violations += [f"event {name}: {e.message}" for e in EVENT_VALIDATORS[name].iter_errors(data)]
            text += f"event: {name}\ndata: {json.dumps(data)}\n\n"
        return httpx.Response(200, content=text.encode(), headers={"content-type": "text/event-stream"})

    def _owned(self, user: str, sid: str) -> dict[str, Any] | None:
        s = self.sessions.get(sid)
        return s if s and s["user"] == user and not s["deleted"] else None

    def _label(self, s: dict[str, Any]) -> tuple[str, str | None]:
        latest = s["turns"][-1]["request_id"] if s["turns"] else None
        summary = s.get("summary")
        if summary and summary.get("covered") == latest:
            return "final", summary["text"]
        if s.get("summary_pending") and s["turns"]:
            return "pending", None
        if s.get("snapshot"):
            return "provisional", s["snapshot"]
        if summary:
            return "provisional", summary["text"]
        return "none", None

    def _view(self, sid: str) -> dict[str, Any]:
        s = self.sessions[sid]
        label, text = self._label(s)
        return {"session_id": sid, "title": s["title"], "created_at": s["created_at"],
                "last_activity_at": s["last_activity_at"], "turns": len(s["turns"]), "summary_label": label,
                "summary_text": text}

    def _file_out(self, f: dict[str, Any]) -> dict[str, Any]:
        return {"file_id": f["file_id"], "format": f["format"], "request_ids": f["request_ids"],
                "file_name": f["file_name"], "size_bytes": len(f["content"]), "pages": 3, "created_at": f["at"],
                "download_url": f"/v1/exports/{f['file_id']}"}

    # ------------------------------------------------------------------ the scripted workflow
    def _turn(self, sid: str, question: str) -> dict[str, Any]:
        s = self.sessions[sid]
        rid = f"r{next(self._ids)}"
        s["title"] = s["title"] or question[:200]
        s["messages"].append({"id": f"{rid}:q", "role": "user", "text": question, "request_id": rid})
        s["last_activity_at"] = _now()
        before = s["context_tokens"] // self.tokens_per_compaction
        s["context_tokens"] += 150
        if s["context_tokens"] // self.tokens_per_compaction > before:
            s["compactions"] += 1
            s["snapshot"] = "Earlier: questions about agreement prices."
        return {"request_id": rid}

    def _answer(self, sid: str, question: str, rid: str | None = None) -> dict[str, Any]:
        s = self.sessions[sid]
        rid = rid or self._turn(sid, question)["request_id"]
        answer = "3 products are priced on agreement 0000012345."
        s["messages"].append({"id": f"{rid}:a", "role": "assistant", "text": answer, "request_id": rid})
        s["turns"].append({"request_id": rid, "question": question, "rows": ROWS})
        trace = {"objects": ["dbo.fact_agreement_item"], "metrics": ["agreement_product_price_per_ea"],
                 "formulas": ["AGREEMENT_DERIVED_EA_AMOUNT"], "filters": ["CONDITION_TYPE = 'ZBPR'"], "joins": [],
                 "as_of": "2026-10-19", "row_count": 3, "truncated": False, "data_mode": "local_mirror", "sql": SQL,
                 "caveats": []}
        calls = [
            {"seq": 1, "kind": "llm", "name": "INTENT_ROUTER_PROMPT", "duration_ms": 120, "status": "ok"},
            {"seq": 2, "kind": "mcp", "name": "resolve_ontology", "duration_ms": 40, "status": "ok"},
            {"seq": 3, "kind": "llm", "name": "GROUNDING_PROMPT", "duration_ms": 200, "status": "ok"},
            {"seq": 4, "kind": "llm", "name": "SQL_GENERATION_PROMPT", "duration_ms": 180, "status": "ok"},
            {"seq": 5, "kind": "mcp", "name": "validate_sql", "duration_ms": 15, "status": "ok"},
            {"seq": 6, "kind": "mcp", "name": "execute_readonly_sql", "duration_ms": 30, "status": "ok"},
            {"seq": 7, "kind": "llm", "name": "ANSWER_SYNTHESIS_PROMPT", "duration_ms": 150, "status": "ok"},
        ]
        api = [{"endpoint": f"{c['kind']}/{c['name']}",
                "logs": {k: v for k, v in c.items() if k not in ("kind", "name")}} for c in calls]
        log_doc = {"request_id": rid, "api": api, "latency_ms": 735}
        for t in s["turns"]:
            if t["request_id"] == rid:
                t["calls"] = calls
                t["latency_ms"] = 735
                t["log"] = log_doc
        return {"request_id": rid, "status": "answered", "answer": answer, "trace": trace, "files": [],
                "calls": calls, "api": api, "log": log_doc}

    def _run(self, sid: str, question: str, resume: dict[str, Any] | None = None) -> list[tuple[str, dict]]:
        s = self.sessions[sid]
        steps = [("manage_context", "Reading the conversation"), ("ground_question", "Finding the documented data"),
                 ("execute_sql", "Running the query"), ("log_turn", "Saving")]
        events = [("progress", {"step": a, "label": b}) for a, b in steps]
        if resume is not None:
            out = self._answer(sid, resume["question"], rid=resume["request_id"])
            s["pending"] = None
            s["turns"][-1]["question"] += f" ({question})"
            return events + [("answer", out), ("done", {"request_id": out["request_id"], "status": "answered",
                                                        "context_tokens": s["context_tokens"]})]
        q = question.lower()
        if "export" in q and "pdf" in q:
            rid = self._turn(sid, question)["request_id"]
            f = self._export(sid, "pdf", rid)
            s["turns"].append({"request_id": rid, "question": question, "rows": None})
            out = {"request_id": rid, "status": "exported", "answer": "Your PDF report is ready.", "trace": None,
                   "files": [self._file_out(f)]}
            return events + [("answer", out), ("done", {"request_id": rid, "status": "exported",
                                                        "context_tokens": s["context_tokens"]})]
        if "price of sku" in q:
            rid = self._turn(sid, question)["request_id"]
            pending = {"kind": "ambiguity", "question": "Which price do you mean?", "options": OPTIONS,
                       "request_id": rid}
            s["pending"] = {**pending, "asked": question}
            s["messages"].append({"id": f"{rid}:c1:a", "role": "assistant", "text": pending["question"],
                                  "request_id": rid})
            return events[:2] + [("clarification", {"request_id": rid, "question": pending}),
                                 ("done", {"request_id": rid, "status": "needs_input",
                                           "context_tokens": s["context_tokens"]})]
        if "churn" in q or "margin accretive" in q or "boom" in q:
            rid = self._turn(sid, question)["request_id"]
            s["turns"].append({"request_id": rid, "question": question, "rows": None})
            if "churn" in q:
                msg = "NOT_DOCUMENTED: churn rate is not in the ontology."
                s["messages"].append({"id": f"{rid}:a", "role": "assistant", "text": msg, "request_id": rid})
                return events[:2] + [("not_documented", {"request_id": rid, "message": msg}),
                                     ("done", {"request_id": rid, "status": "not_documented", "context_tokens": 300})]
            status = "unavailable" if "margin" in q else "failed"
            msg = ("UNAVAILABLE_LOCALLY: usp_CPQ_Prompt_MarginAccretive needs Fabric." if status == "unavailable"
                   else "The data service is not reachable right now.")
            return events[:2] + [("error", {"code": status, "message": msg, "request_id": rid}),
                                 ("done", {"request_id": rid, "status": status, "context_tokens": 300})]
        out = self._answer(sid, question)
        if "all products" in q:  # a long answer: 10-row preview, then the offer of every row in Excel
            out["payload"] = long_payload(out["request_id"], out["answer"])
            s["turns"][-1]["rows"] = LONG_ROWS
        if q in ("yes", "give me all the data in excel"):
            offered = next((t for t in reversed(s["turns"][:-1]) if t.get("rows")), None)
            if offered:
                out["answer"] = f"Here are all {len(offered['rows'])} rows as an Excel file."
                out["payload"] = {"payload_version": "1.0", "status": "answer", "request_id": out["request_id"], "blocks": [
                    {"type": "text", "markdown": out["answer"]},
                    {"type": "file", "file_id": offered["request_id"], "format": "xlsx",
                     "file_name": f"results-{offered['request_id']}.xlsx", "source": "result",
                     "request_id": offered["request_id"], "row_count": len(offered["rows"]),
                     "download_url": f"/v1/sessions/{sid}/results/{offered['request_id']}/download?format=xlsx"}]}
        return events + [("answer", out), ("done", {"request_id": out["request_id"], "status": "answered",
                                                    "context_tokens": s["context_tokens"]})]

    def _export(self, sid: str, fmt: str, rid: str | None = None) -> dict[str, Any]:
        s = self.sessions[sid]
        fid = str(uuid.uuid4())
        f = {"file_id": fid, "format": fmt, "user": s["user"], "session_id": sid,
             "request_ids": [t["request_id"] for t in s["turns"] if t.get("rows")][-1:],
             "file_name": f"Session_Results_{_now()[:10]}.{fmt}", "content": PDF if fmt == "pdf" else PPTX, "at": _now()}
        self.files[fid] = f
        s["files"].append(fid)
        return f

    # ------------------------------------------------------------------ routes
    def handle(self, request: httpx.Request) -> httpx.Response:
        method, path = request.method, request.url.path
        self.calls.append((method, path))
        body = json.loads(request.content) if request.content else None
        if path == "/auth/dev-token" and method == "POST":
            token = f"dev-{next(self._ids)}"
            self.tokens[token] = body["user_id"]
            return self._json(request, 200, {"access_token": token, "token_type": "Bearer",
                                             "expires_in": body.get("ttl_s", 3600)})
        if path == "/health" and method == "GET":
            return self._json(request, 200, {"status": "ok"})
        if path == "/ready" and method == "GET":
            return self._json(request, 200, {"status": "ready"})
        auth = request.headers.get("authorization", "")
        user = self.tokens.get(auth.removeprefix("Bearer "))
        if user is None:
            return self._error(request, 401, "unauthorized", "The access token is not valid.")
        parts = path.strip("/").split("/")
        if path == "/v1/me":
            return self._json(request, 200, {"user_id": user, "roles": [], "environment": self.environment,
                                             "features": {"procedures_available": self.environment == "azure",
                                                          "exports": ["pptx", "pdf"],
                                                          "data_mode": "local_mirror" if self.environment == "local"
                                                          else "fabric"}})
        if path == "/v1/sessions" and method == "POST":
            sid = self.session_of(user, title=(body or {}).get("title"))
            return self._json(request, 201, self._view(sid))
        if path == "/v1/sessions" and method == "GET":
            q = (request.url.params.get("q") or "").lower()
            size, page = int(request.url.params.get("page_size", 20)), int(request.url.params.get("page", 1))
            mine = [sid for sid, s in self.sessions.items() if s["user"] == user and not s["deleted"]]
            mine.sort(key=lambda sid: self.sessions[sid]["last_activity_at"], reverse=True)
            if q:
                mine = [sid for sid in mine if q in (self.sessions[sid]["title"] or "").lower()
                        or q in (self._label(self.sessions[sid])[1] or "").lower()]
            chunk = mine[(page - 1) * size: page * size + 1]
            return self._json(request, 200, {"items": [self._view(sid) for sid in chunk[:size]], "page": page,
                                             "page_size": size, "has_more": len(chunk) > size})
        if parts[:2] == ["v1", "exports"]:
            f = self.files.get(parts[2])
            if not f or f["user"] != user or not self._owned(user, f["session_id"]):
                return self._error(request, 404, "not_found", "Not found.")
            ctype = "application/pdf" if f["format"] == "pdf" else \
                "application/vnd.openxmlformats-officedocument.presentationml.presentation"
            return httpx.Response(200, content=f["content"], headers={
                "content-type": ctype, "content-disposition": f'attachment; filename="report-{f["file_id"][:8]}.{f["format"]}"'})
        if parts[:2] != ["v1", "sessions"] or len(parts) < 3:
            return self._error(request, 404, "not_found", "Not found.")
        sid, rest = parts[2], parts[3:]
        s = self._owned(user, sid)
        if s is None:
            return self._error(request, 404, "not_found", "Not found.")
        if not rest and method == "GET":
            label, text = self._label(s)
            files = [self._file_out(self.files[f]) for f in s["files"]]
            return self._json(request, 200, {**self._view(sid), "objects_used": ["dbo.fact_agreement_item"]
                                             if s["turns"] else [], "files": files,
                                             "summary_status": "done" if s.get("summary") else None,
                                             "summary_covered_through": (s.get("summary") or {}).get("covered"),
                                             "last_snapshot_at": None})
        if not rest and method == "DELETE":
            s["deleted"] = True
            return httpx.Response(204)
        action = rest[0]
        if action == "messages" and method == "GET":
            pending = s.get("pending")
            return self._json(request, 200, {"messages": s["messages"], "running_summary": s.get("snapshot"),
                                             "pending": {k: v for k, v in pending.items() if k != "asked"}
                                             if pending else None})
        if action == "messages" and method == "POST":
            return self._sse(request, self._run(sid, body["text"]))
        if action == "stop" and method == "POST":
            self.stops.append(sid)
            return self._json(request, 200, {"stopped": True})
        if action == "resume":
            if not s.get("pending"):
                return self._error(request, 409, "nothing_to_resume", "This session is not waiting for an answer.")
            p = s["pending"]
            return self._sse(request, self._run(sid, body["answer"], resume={"question": p["asked"],
                                                                              "request_id": p["request_id"]}))
        if action == "context":
            return self._json(request, 200, {"context_tokens": s["context_tokens"], "budget_tokens": 16000,
                                             "compact_at_tokens": 12000, "compaction_count": s["compactions"],
                                             "compaction_failed": False, "last_snapshot_at": None})
        if action == "turns" and method == "GET" and len(rest) >= 2:
            turn = next((t for t in s["turns"] if t["request_id"] == rest[1]), None)
            if turn is None:
                return self._error(request, 404, "not_found", "Not found.")
            calls = list(turn.get("calls") or [])
            log_doc = turn.get("log") or {
                "request_id": rest[1],
                "api": [{"endpoint": f"{c.get('kind')}/{c.get('name')}",
                         "logs": {k: v for k, v in c.items() if k not in ("kind", "name")}} for c in calls],
                "latency_ms": turn.get("latency_ms"),
            }
            return self._json(request, 200, {
                "request_id": rest[1], "question": turn.get("question") or "",
                "answer": next((m["text"] for m in s["messages"] if m.get("request_id") == rest[1]
                                and m.get("role") == "assistant"), None),
                "intent": "analytics", "status": "answered" if turn.get("rows") else None,
                "latency_ms": turn.get("latency_ms"), "calls": calls,
                "api": log_doc.get("api") or [], "log": log_doc})
        if action == "results" and len(rest) == 3 and rest[2] == "download":
            turn = next((t for t in s["turns"] if t["request_id"] == rest[1] and t.get("rows")), None)
            if turn is None:
                return self._error(request, 404, "not_found", "Not found.")
            fmt_ = request.url.params.get("format", "csv")
            self.downloads.append((rest[1], fmt_))
            return httpx.Response(200, content=b"PK fake workbook" if fmt_ == "xlsx" else b"a,b\n", request=request,
                                  headers={"content-disposition": f'attachment; filename="{rest[1]}.{fmt_}"'})
        if action == "results":
            turn = next((t for t in s["turns"] if t["request_id"] == rest[1] and t.get("rows")), None)
            if turn is None:
                return self._error(request, 404, "not_found", "Not found.")
            limit = int(request.url.params.get("limit", 500))
            return self._json(request, 200, {"request_id": rest[1], "columns": COLUMNS, "rows": turn["rows"][:limit],
                                             "row_count": 3, "truncated": False, "shown": min(limit, 3), "sql": SQL,
                                             "as_of": "2026-12-03", "data_through": "2026-10-19",
                                             "data_mode": "local_mirror"})
        if action == "end":
            if not s["turns"]:
                return self._json(request, 200, {"session_id": sid, "status": "empty", "summary_text": None,
                                                 "covered_through_request_id": None, "trigger": None, "attempts": 0})
            latest = s["turns"][-1]["request_id"]
            s["summary"] = {"text": f"The user asked {len(s['turns'])} question(s) about agreement prices.",
                            "covered": latest}
            return self._json(request, 200, {"session_id": sid, "status": "done", "summary_text": s["summary"]["text"],
                                             "covered_through_request_id": latest, "trigger": "end", "attempts": 1})
        if action == "exports":
            if not any(t.get("rows") for t in s["turns"]):
                return self._error(request, 409, "export_not_possible", "There are no results to export yet.")
            f = self._export(sid, body["format"])
            return self._json(request, 201, {"request_id": f"r{next(self._ids)}", "message":
                                             f"Your {body['format'].upper()} report is ready.",
                                             "files": [self._file_out(f)]})
        if action == "feedback":
            if not any(t["request_id"] == body["request_id"] for t in s["turns"]):
                return self._error(request, 404, "not_found", "Not found.")
            self.feedback.append({"user": user, "session_id": sid, **body})
            return self._json(request, 201, {"request_id": body["request_id"], "rating": body["rating"],
                                             "comment": body.get("comment")})
        return self._error(request, 404, "not_found", "Not found.")


LONG_ROWS = [[f"0000000000001{i:05d}", 10.0 + i] for i in range(25)]


def long_payload(rid: str, answer: str) -> dict[str, Any]:
    """What the API sends for a 25-row answer: the words first, a 10-row table, then the Excel offer."""
    cols = [{"key": "agreement_prod_num", "label": "Product", "value_type": "string", "semantic_type": "id"},
            {"key": "agreement_derived_ea_amount", "label": "Price per each", "value_type": "decimal",
             "semantic_type": "currency"}]
    rows = [[{"v": a, "d": a}, {"v": b, "d": f"{b:.2f}"}] for a, b in LONG_ROWS[:10]]
    return {"payload_version": "1.0", "status": "answer", "request_id": rid, "blocks": [
        {"type": "text", "markdown": answer},
        {"type": "table", "title": None, "columns": cols, "rows": rows, "row_count_shown": 10, "total_rows": 25,
         "truncated": True},
        {"type": "notice", "level": "info", "code": "MORE_ROWS", "title": "More rows available",
         "message": "This result has 25 rows and the chat shows the first 10. Would you like all 25 rows in Excel?"}]}


def days_ago(n: int) -> str:
    return (datetime.now(timezone.utc) - timedelta(days=n)).isoformat()
