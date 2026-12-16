"""The Gradio app (plan_ui.md §4 – §6): history sidebar, chat with progress steps and clarification buttons,
details tabs (Results / SQL / Grounding trace / API calls / Request logs / Downloads), exports, feedback, End session, New chat and the
context meter. It talks only to the REST API (``api_client``); downloads come through the API's owner-checked
``/v1/exports/{file_id}`` route into a private temp folder, never through ``allowed_paths``.

    python -m nl2sql_ui            # http://UI_HOST:UI_PORT (share is always off)

Every handler updates the per-browser ``state`` and redraws the screen from it (``UiController.render``), so
the handlers are plain Python and are tested without a browser.
"""
from __future__ import annotations

import copy
import json
import logging
import re
import tempfile
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import gradio as gr
import httpx

from nl2sql_ui import formatting as fmt
from nl2sql_ui.api_client import ApiClient, ApiError, AuthExpired
from nl2sql_ui.config import Settings
from nl2sql_ui.identity import SIGN_IN_PATH, DevTokens, NotSignedIn, resolve
from nl2sql_ui.theme import CSS, theme

log = logging.getLogger("nl2sql_ui")

MAX_OPTIONS = 6  # clarification buttons
TERMINAL = ("answer", "clarification", "not_documented", "error")
_SAFE_NAME = re.compile(r"[^A-Za-z0-9._-]")


def download_name(f: dict[str, Any], header_name: str) -> str:
    """The export reply's ``file_name`` (what the answer told the user), else the download's own name; made safe
    for the file system and always ending in the file's format."""
    ext = f".{f['format']}"
    name = _SAFE_NAME.sub("_", Path(f.get("file_name") or header_name or "").name).lstrip(".")
    return name if name.lower().endswith(ext) else f"{name or 'report'}{ext}"


def new_state() -> dict[str, Any]:
    return {"session_id": None, "pending": None, "chat": [], "turns": {}, "environment": None, "user": None,
            "compactions": 0, "context": None, "details": empty_details(), "downloads": [], "history": [],
            "query": "", "selected": None, "card": "_Select a session to see its summary._", "as_of": None,
            "api_ok": None, "mcp_ok": None, "selected_request_id": None, "request_choices": [],
            "ui_env": "Local", "api_base_url": None, "request_url_hits": {}, "live_api_hits": [],
            "request_log_cache": {}, "connected": None, "running": None}


def empty_details() -> dict[str, Any]:
    return {"headers": [], "rows": [], "note": "", "sql": "", "trace": "_Ask a question to see what the answer is "
                                                                        "based on._",
            "calls": "_Ask a question to see the underlying API calls._",
            "request_log": fmt.request_log_json(None)}


class UiProblem(Exception):
    """A user-facing message (already worded for the chat)."""


class UiController:
    def __init__(self, settings: Settings, *, transport: httpx.BaseTransport | None = None,
                 download_root: Path | None = None) -> None:
        self.s = settings
        self.transport = transport
        self.dev_tokens = (DevTokens(settings.API_BASE_URL, settings.UI_LOCAL_USER, transport=transport)
                           if settings.dev_login else None)
        self.download_root = download_root or Path(tempfile.mkdtemp(prefix="nl2sql_ui_"))

    # ------------------------------------------------------------------ plumbing
    def _base_url(self, state: dict[str, Any] | None = None) -> str:
        if state and state.get("api_base_url"):
            return str(state["api_base_url"]).rstrip("/")
        return self.s.API_BASE_URL.rstrip("/")

    def client(self, request: Any, state: dict[str, Any] | None = None) -> ApiClient:
        try:
            ident = resolve(self.s, request, self.dev_tokens)
        except NotSignedIn as exc:
            raise UiProblem(self._sign_in()) from exc
        return ApiClient(self._base_url(state), ident.token, timeout_s=self.s.API_TIMEOUT_S,
                         transport=self.transport, on_auth_failure=ident.renew)

    def _sign_in(self) -> str:
        return fmt.SIGN_IN_AGAIN + ("" if self.s.dev_login else f" [Sign in]({SIGN_IN_PATH})")

    def problem(self, exc: Exception) -> str:
        """Any failure as a sentence for the user: never a raw status code or exception text (UI-06)."""
        if isinstance(exc, UiProblem):
            return str(exc)
        if isinstance(exc, AuthExpired):
            return self._sign_in()
        if isinstance(exc, ApiError):
            return exc.message
        if isinstance(exc, httpx.HTTPError):
            return "The service is not reachable right now. Please try again in a moment."
        log.exception("UI handler failed")
        return "Something went wrong in the app. Please try again."

    def render(self, state: dict[str, Any], *, clear_input: bool = False, input_text: str | None = None) -> tuple:
        d = state["details"]
        pending = state.get("pending") or {}
        options = [str(o) for o in (pending.get("options") or [])][:MAX_OPTIONS]
        if not pending:  # one-click replies to an offer in the last answer ("Yes, all 250 rows in Excel")
            options = [q["label"] for q in state.get("quick_replies") or []][:MAX_OPTIONS]
        buttons = [gr.update(value=options[i], visible=True) if i < len(options) else gr.update(visible=False)
                   for i in range(MAX_OPTIONS)]
        api_env = (state.get("environment") or ("local" if self.s.is_local else "azure")).upper()
        ui_env = state.get("ui_env") or "Local"
        sub = []
        if state.get("user"):
            sub.append(f"signed in as {state['user']}")
        if state.get("session_id"):
            sub.append(f"session {state['session_id'][:8]}")
        if state.get("as_of"):
            sub.append(f"as of {state['as_of']}")
        status = fmt.status_pills(api_ok=state.get("api_ok"), mcp_ok=state.get("mcp_ok"))
        header = (f"## {self.s.UI_TITLE} <span class='env-badge'>{ui_env}</span> "
                  f"<span class='env-badge env-api'>API {api_env}</span>\n"
                  f"{' · '.join(sub) if sub else 'Ask a question about the Gold layer.'}\n"
                  f"{status}")
        env_choices = list(self.s.env_urls())
        activity = fmt.api_activity_markdown(
            base_url=self._base_url(state), hits=state.get("live_api_hits") or [],
            connected=state.get("connected") if state.get("connected") is not None else state.get("api_ok"))
        return (
            copy.deepcopy(state["chat"]), state,
            gr.update(value=input_text) if input_text is not None else gr.update(value="") if clear_input
            else gr.update(), *buttons,
            gr.update(value={"headers": d["headers"], "data": d["rows"]} if d["headers"] else None),
            d["note"], d["sql"], d["trace"], d.get("calls") or "",
            gr.update(choices=state.get("request_choices") or [], value=state.get("selected_request_id")),
            d.get("request_log") or fmt.request_log_json(None),
            list(state["downloads"]) or None,
            fmt.context_meter(state.get("context")),
            gr.update(choices=state["history"], value=state.get("selected")), state["card"], header,
            gr.update(choices=env_choices, value=ui_env if ui_env in env_choices else env_choices[0]),
            activity,
        )

    def _refresh_history(self, client: ApiClient, state: dict[str, Any]) -> None:
        page = client.list_sessions(state.get("query") or None, page_size=self.s.UI_HISTORY_PAGE_SIZE)
        state["history"] = fmt.history_choices(page["items"])
        if state.get("selected") not in {sid for _, sid in state["history"]}:
            state["selected"] = None

    def _refresh_context(self, client: ApiClient, state: dict[str, Any]) -> None:
        if not state.get("session_id"):
            state["context"] = None
            return
        ctx = client.context(state["session_id"])
        if ctx.get("compaction_count", 0) > state.get("compactions", 0):
            state["chat"].append({"role": "assistant", "content": fmt.COMPACTION_NOTE,
                                  "metadata": {"title": "Context compacted"}})
        state["compactions"] = ctx.get("compaction_count", 0)
        state["context"] = ctx

    def _refresh_status(self, client: ApiClient, state: dict[str, Any]) -> None:
        try:
            probe = client.probe_connections()
            state["api_ok"], state["mcp_ok"] = bool(probe.get("api")), bool(probe.get("mcp"))
        except Exception:  # noqa: BLE001 - status chips stay red / unknown
            state["api_ok"], state["mcp_ok"] = False, False

    def _download(self, client: ApiClient, files: list[dict[str, Any]], state: dict[str, Any]) -> None:
        for f in files:
            got = client.download(f["file_id"])
            folder = self.download_root / uuid.uuid4().hex
            folder.mkdir(parents=True)
            path = folder / download_name(f, got.file_name)
            path.write_bytes(got.content)
            state["downloads"].append(str(path))

    def _download_results(self, client: ApiClient, state: dict[str, Any], data: dict[str, Any]) -> None:
        """``file`` blocks with ``source: "result"`` (every row of an earlier table) come from the result
        download endpoint, not from ``/v1/exports``; save them under Downloads like report files."""
        for b in (data.get("payload") or {}).get("blocks") or []:
            if b.get("type") != "file" or b.get("source") != "result" or not b.get("request_id"):
                continue
            file_format = b.get("format") or "xlsx"
            try:
                got = client.result_download(state["session_id"], b["request_id"], file_format)
            except Exception as exc:  # noqa: BLE001 - the chat says what went wrong
                state["chat"].append(fmt.error_message(self.problem(exc)))
                continue
            folder = self.download_root / uuid.uuid4().hex
            folder.mkdir(parents=True)
            path = folder / download_name({"format": file_format, "file_name": b.get("file_name")},
                                          b.get("file_name") or got.file_name)
            path.write_bytes(got.content)
            state["downloads"].append(str(path))

    def _apply_calls(self, client: ApiClient, state: dict[str, Any], data: dict[str, Any],
                     *, ui_respond: dict[str, Any] | None = None) -> None:
        """Fill the API calls + Request logs tabs (URL hits + server LLM/MCP + UI respond)."""
        calls = list(data.get("calls") or [])
        log_doc = data.get("log") if isinstance(data.get("log"), dict) else None
        latency_ms = None
        rid = data.get("request_id")
        if rid and state.get("session_id"):
            try:
                turn = client.turn(state["session_id"], rid)
                if not calls:
                    calls = list(turn.get("calls") or [])
                if not log_doc or not (log_doc.get("api") or []):
                    # Prefer the richer GET turn document (includes outcome message on failures).
                    turn_log = turn.get("log") if isinstance(turn.get("log"), dict) else None
                    if turn_log:
                        log_doc = turn_log
                latency_ms = turn.get("latency_ms")
                if turn.get("answer") and isinstance(log_doc, dict) and "answer" not in log_doc:
                    log_doc = {**log_doc, "answer": turn.get("answer"),
                               "status": turn.get("status") or log_doc.get("status"),
                               "question": turn.get("question") or log_doc.get("question")}
            except ApiError:
                pass
        d = state.setdefault("details", empty_details())
        d["calls"] = fmt.calls_markdown(calls, latency_ms=latency_ms)
        if not log_doc:
            log_doc = {"request_id": rid, "api": [
                {"endpoint": f"{c.get('kind')}/{c.get('name')}",
                 "logs": {k: v for k, v in c.items() if k not in ("kind", "name")}} for c in calls]}
            if latency_ms is not None:
                log_doc["latency_ms"] = latency_ms
        # Terminal SSE error frames carry the failure text even when call_log is empty.
        if ui_respond and ui_respond.get("message") and isinstance(log_doc, dict):
            log_doc = {
                **log_doc,
                "answer": log_doc.get("answer") or ui_respond.get("message"),
                "status": log_doc.get("status") or ui_respond.get("status") or "failed",
            }
            api = list(log_doc.get("api") or [])
            if not any(isinstance(e, dict) and e.get("endpoint") == "turn/outcome" for e in api):
                api = api + [{"endpoint": "turn/outcome",
                              "logs": {"kind": "outcome",
                                       "status": log_doc.get("status") or "failed",
                                       "message": ui_respond.get("message")}}]
                log_doc = {**log_doc, "api": api}
        url_hits = list((state.get("request_url_hits") or {}).get(rid) or client.url_hits or [])
        if rid and client.url_hits:
            state.setdefault("request_url_hits", {})[rid] = list(client.url_hits)
            url_hits = list(client.url_hits)
        merged = fmt.merge_request_log(
            request_id=rid, server_log=log_doc, url_hits=url_hits, ui_respond=ui_respond,
            env=state.get("ui_env") or "Local")
        d["request_log"] = fmt.request_log_json(merged)
        if rid:
            state.setdefault("request_log_cache", {})[rid] = merged
            state["selected_request_id"] = rid
            state["request_choices"] = fmt.request_choices(state.get("turns"))

    def select_request(self, request_id: str | None, state: dict[str, Any], request: Any = None) -> tuple:
        """Load Request logs JSON for a request id picked from the chat turns."""
        state = state or new_state()
        rid = (request_id or "").strip() or None
        state["selected_request_id"] = rid
        if not rid or not state.get("session_id"):
            state.setdefault("details", empty_details())["request_log"] = fmt.request_log_json(None)
            return self.render(state)
        cached = (state.get("request_log_cache") or {}).get(rid)
        try:
            client = self.client(request, state)
            turn = client.turn(state["session_id"], rid)
            self._apply_calls(client, state, {"request_id": rid, "calls": turn.get("calls") or [],
                                              "log": turn.get("log")})
        except Exception as exc:  # noqa: BLE001
            if cached:
                state.setdefault("details", empty_details())["request_log"] = fmt.request_log_json(cached)
            else:
                url_hits = list((state.get("request_url_hits") or {}).get(rid) or [])
                fallback = fmt.merge_request_log(
                    request_id=rid,
                    server_log={"request_id": rid, "api": [], "status": "failed",
                                "answer": "Turn details were not available from the API."},
                    url_hits=url_hits,
                    ui_respond={"event": "select_request", "status": "error",
                                "message": self.problem(exc)},
                    env=state.get("ui_env") or "Local")
                state.setdefault("details", empty_details())["request_log"] = fmt.request_log_json(fallback)
                state.setdefault("request_log_cache", {})[rid] = fallback
        return self.render(state)

    def _details(self, client: ApiClient, state: dict[str, Any], data: dict[str, Any]) -> None:
        from nl2sql_ui.renderers import details_from_blocks, envelope_from_event

        payload = envelope_from_event("answer", data) or {}
        trace = data.get("trace") or payload.get("grounding_trace") or {}
        prev = state.get("details") or empty_details()
        d = empty_details()
        if trace:
            d["trace"] = fmt.trace_markdown(trace, state.get("environment") or "local")
            d["sql"] = trace.get("sql") or ""
        else:
            # Follow-ups often have no new grounding — keep the last data turn's details visible.
            d["trace"] = prev.get("trace") or fmt.trace_markdown(None, state.get("environment") or "local")
            d["sql"] = prev.get("sql") or ""
        preview = details_from_blocks(payload.get("blocks"))
        if preview.get("headers") is not None:
            d.update(headers=preview["headers"], rows=preview["rows"] or [], note=preview.get("note") or "")
        # Follow-up answers may attach the prior turn's grounding_trace; load that result, not this request_id.
        result_rid = data.get("request_id")
        ref = None
        if isinstance(trace, dict):
            ref = trace.get("result_ref")
        if not ref and isinstance(payload, dict):
            ref = payload.get("result_ref")
        if isinstance(ref, str) and "/" in ref:
            result_rid = ref.split("/", 1)[1] or result_rid
        elif prev.get("headers") and not preview.get("headers"):
            # Text-only follow-up: keep prior Results; do not fetch this request's empty result.
            result_rid = None
        if (data.get("status") == "answered" and result_rid
                and (trace.get("row_count") is not None or preview.get("headers"))):
            try:
                res = client.result(state["session_id"], result_rid, limit=self.s.UI_MAX_TABLE_ROWS)
            except ApiError:
                res = None
            if res is not None:
                d.update(headers=res.get("columns") or d["headers"], rows=res.get("rows") or d["rows"],
                         note=fmt.results_note(res), sql=res.get("sql") or d["sql"], result_rid=result_rid)
                state["as_of"] = res.get("data_through") or res.get("as_of") or state.get("as_of")
        if not d.get("headers") and prev.get("headers"):
            d.update(headers=prev["headers"], rows=prev.get("rows") or [], note=prev.get("note") or "")
        if not d.get("result_rid") and prev.get("result_rid") and d.get("headers") == prev.get("headers"):
            d["result_rid"] = prev["result_rid"]
        if not d.get("sql") and prev.get("sql"):
            d["sql"] = prev["sql"]
        if not (d.get("trace") or "").strip() or d.get("trace", "").startswith("_Ask a question"):
            if prev.get("trace") and not str(prev["trace"]).startswith("_Ask a question"):
                d["trace"] = prev["trace"]
        if payload.get("as_of"):
            state["as_of"] = payload["as_of"] or state.get("as_of")
        # Preserve request_log / calls if already filled; send() refreshes them with URL hits.
        d["calls"] = prev.get("calls") or d.get("calls")
        d["request_log"] = prev.get("request_log") or d.get("request_log")
        state["details"] = d

    # ------------------------------------------------------------------ events
    def load(self, state: dict[str, Any] | None, request: Any = None) -> tuple:
        state = state or new_state()
        try:
            if not state.get("api_base_url"):
                state["api_base_url"] = self.s.API_BASE_URL.rstrip("/")
                state["ui_env"] = "Local"
            client = self.client(request, state)
            self._refresh_status(client, state)
            me = client.me()
            state["environment"], state["user"] = me["environment"], me["user_id"]
            self._refresh_history(client, state)
        except Exception as exc:  # noqa: BLE001 - shown to the user
            if state.get("api_ok") is None:
                state["api_ok"], state["mcp_ok"] = False, False
            state["chat"].append(fmt.error_message(self.problem(exc)))
        return self.render(state)

    def change_env(self, ui_env: str, state: dict[str, Any], request: Any = None) -> tuple:
        """Dropdown Local / Dev / Prod — retargets API base URL; does not connect until Connect."""
        state = state or new_state()
        urls = self.s.env_urls()
        choice = ui_env if ui_env in urls else next(iter(urls))
        keep = {k: state.get(k) for k in ("user",)}
        state = new_state()
        state.update(keep)
        state["ui_env"] = choice
        state["api_base_url"] = urls[choice]
        state["connected"] = None
        state["live_api_hits"] = []
        if self.dev_tokens is not None:
            self.dev_tokens.base_url = state["api_base_url"]  # type: ignore[attr-defined]
        state["chat"].append({
            "role": "assistant",
            "content": (f"Environment set to **{choice}** (`{state['api_base_url']}`).\n\n"
                        "Click **Connect** to establish the API connection."),
            "metadata": {"title": "Environment"},
        })
        return self.render(state)

    def connect(self, ui_env: str | None, state: dict[str, Any], request: Any = None) -> tuple:
        """Establish connection to the selected env's API (``/health`` + ``/ready`` + ``/v1/me``)."""
        state = state or new_state()
        urls = self.s.env_urls()
        choice = (ui_env if ui_env in urls else None) or state.get("ui_env") or "Local"
        if choice not in urls:
            choice = next(iter(urls))
        state["ui_env"] = choice
        state["api_base_url"] = urls[choice]
        if self.dev_tokens is not None:
            self.dev_tokens.base_url = state["api_base_url"]  # type: ignore[attr-defined]
        hits = [f"GET /health", f"GET /ready", f"GET /v1/me"]
        state["live_api_hits"] = list(hits)
        try:
            client = self.client(request, state)
            client.clear_url_hits()
            self._refresh_status(client, state)
            me = client.me()
            state["environment"], state["user"] = me["environment"], me["user_id"]
            state["connected"] = bool(state.get("api_ok"))
            state["live_api_hits"] = fmt.format_url_hits(client.url_hits) or hits
            self._refresh_history(client, state)
            state["chat"].append({
                "role": "assistant",
                "content": (
                    f"**Connected** to **{choice}** (`{state['api_base_url']}`).\n\n"
                    f"- API: {'up' if state.get('api_ok') else 'down'}\n"
                    f"- MCP: {'up' if state.get('mcp_ok') else 'down'}\n"
                    f"- User: `{state.get('user')}`\n\n"
                    "**API hits**\n" + "\n".join(f"- `{h}`" for h in state["live_api_hits"])
                ),
                "metadata": {"title": "Connect"},
            })
        except Exception as exc:  # noqa: BLE001
            state["api_ok"], state["mcp_ok"], state["connected"] = False, False, False
            state["chat"].append(fmt.error_message(
                f"Could not connect to `{state['api_base_url']}`: {self.problem(exc)}"))
        return self.render(state)

    def send(self, text: str, state: dict[str, Any], request: Any = None) -> Iterator[tuple]:
        text = (text or "").strip()
        if not text:
            yield self.render(state)
            return
        state["chat"].append(fmt.user_message(text))
        progress_at = len(state["chat"])
        state["chat"].append(fmt.progress_message([], done=False, api_hits=["(starting…)"]))
        labels: list[str] = []
        resuming = state.get("pending") is not None
        state["pending"] = None
        state["quick_replies"] = []
        # What Stop needs: the question to give back, and where this turn's messages start.
        state["running"] = {"text": text, "at": progress_at}
        yield self.render(state, clear_input=True)
        try:
            client = self.client(request, state)
            client.clear_url_hits()
            if not state.get("session_id"):
                state["live_api_hits"] = ["POST /v1/sessions  (in flight…)"]
                state["chat"][progress_at] = fmt.progress_message(
                    labels, done=False, api_hits=state["live_api_hits"])
                yield self.render(state)
                state["session_id"] = client.create_session(title=text[:200])["session_id"]
                state["live_api_hits"] = fmt.format_url_hits(client.url_hits)

            path = (f"/v1/sessions/{state['session_id']}/resume" if resuming
                    else f"/v1/sessions/{state['session_id']}/messages")
            inflight = f"POST {path}"
            state["live_api_hits"] = fmt.format_url_hits(client.url_hits, inflight=inflight)
            state["chat"][progress_at] = fmt.progress_message(
                labels, done=False, api_hits=state["live_api_hits"])
            yield self.render(state)

            stream = client.resume(state["session_id"], text) if resuming else client.send(state["session_id"], text)
            for event, data in stream:
                if event == "progress":
                    labels.append(data["label"])
                    state["live_api_hits"] = fmt.format_url_hits(client.url_hits, inflight=inflight)
                    state["chat"][progress_at] = fmt.progress_message(
                        labels, done=False, api_hits=state["live_api_hits"])
                    yield self.render(state)
                elif event in TERMINAL:
                    state["live_api_hits"] = fmt.format_url_hits(client.url_hits)
                    state["chat"][progress_at] = fmt.progress_message(
                        labels, done=True, api_hits=state["live_api_hits"])
                    reply = fmt.terminal_message(event, data)
                    rid = data.get("request_id")
                    if rid:
                        user_idx = progress_at - 1
                        if 0 <= user_idx < len(state["chat"]) and state["chat"][user_idx].get("role") == "user":
                            state["chat"][user_idx] = fmt.with_request_id(state["chat"][user_idx], rid)
                        reply = fmt.with_request_id(reply, rid)
                    state["chat"].append(reply)
                    ui_respond = {"event": event, "status": data.get("status") or event,
                                  "chars": len(str(reply.get("content") or ""))}
                    if event in ("error", "not_documented"):
                        ui_respond["message"] = (data.get("message") or data.get("answer") or "")[:2000]
                        ui_respond["status"] = data.get("code") or data.get("status") or event
                    if rid:
                        state["turns"][str(len(state["chat"]) - 1)] = rid
                        state["request_choices"] = fmt.request_choices(state.get("turns"))
                        state["selected_request_id"] = rid
                        state.setdefault("request_url_hits", {})[rid] = list(client.url_hits)
                    if event == "clarification":
                        state["pending"] = data.get("question") or {}
                    if event == "answer":
                        self._details(client, state, data)
                        self._download(client, data.get("files") or [], state)
                        self._download_results(client, state, data)
                        state["quick_replies"] = fmt.quick_replies(data.get("payload"))
                        state["live_api_hits"] = fmt.format_url_hits(client.url_hits)
                        self._apply_calls(client, state, data, ui_respond=ui_respond)
                    else:
                        self._apply_calls(client, state, data, ui_respond=ui_respond)
                    yield self.render(state)
            self._refresh_context(client, state)
            self._refresh_history(client, state)
            self._refresh_status(client, state)
        except Exception as exc:  # noqa: BLE001
            if state["chat"][progress_at].get("metadata", {}).get("status") == "pending":
                state["chat"][progress_at] = fmt.progress_message(labels, done=True)
            state["chat"].append(fmt.error_message(self.problem(exc)))
            if isinstance(exc, ApiError) and exc.code == "nothing_to_resume":
                state["pending"] = None
        state["running"] = None
        yield self.render(state)

    def stop(self, state: dict[str, Any], request: Any = None) -> tuple:
        """The Stop button (Gradio has already cancelled the running ``send``): stop the turn on the server,
        drop its half-finished messages, and put the question back in the box to edit."""
        run = state.get("running")
        if not run:
            return self.render(state)
        state["running"] = None
        if state.get("session_id"):
            try:
                self.client(request, state).stop(state["session_id"])
            except Exception as exc:  # noqa: BLE001 - the turn may already have ended; nothing to undo
                log.info("stop not confirmed: %s", type(exc).__name__)
        at = run["at"]
        chat = state["chat"]
        if len(chat) == at + 1 and at >= 1 and chat[at - 1].get("role") == "user":  # no reply arrived yet
            del chat[at - 1:]
        state["pending"] = None  # a stopped answer to a clarification discards that question too
        gr.Info("Stopped. Edit your question and send it again.")
        return self.render(state, input_text=run["text"])

    def edit(self, index: int, value: str, state: dict[str, Any], request: Any = None) -> Iterator[tuple]:
        """A sent question edited in the chat: keep the history as it was and ask the edited question."""
        text = (value if isinstance(value, str) else str(value or "")).strip()
        if state.get("running") or not text:
            yield self.render(state)
            return
        yield from self.send(text, state, request)

    def clarify(self, index: int, state: dict[str, Any], request: Any = None) -> Iterator[tuple]:
        """An option button: a clarification answer, or else a quick reply to the last answer's offer."""
        if state.get("pending"):
            options = [str(o) for o in (state["pending"].get("options") or [])]
        else:
            options = [q["text"] for q in state.get("quick_replies") or []]
        if index >= len(options):
            yield self.render(state)
            return
        yield from self.send(options[index], state, request)

    def new_chat(self, state: dict[str, Any], request: Any = None) -> tuple:
        keep = {k: state.get(k) for k in ("environment", "user", "query", "history", "selected", "card",
                                          "api_ok", "mcp_ok")}
        state = {**new_state(), **keep}
        try:
            client = self.client(request, state)
            # creating the session also queues summaries of the user's earlier sessions (plan_ui.md §5.5)
            state["session_id"] = client.create_session()["session_id"]
            self._refresh_context(client, state)
            self._refresh_history(client, state)
            self._refresh_status(client, state)
        except Exception as exc:  # noqa: BLE001
            state["chat"].append(fmt.error_message(self.problem(exc)))
        return self.render(state, clear_input=True)

    def end_session(self, state: dict[str, Any], request: Any = None) -> tuple:
        if not state.get("session_id"):
            state["chat"].append(fmt.error_message("There is no open session to end."))
            return self.render(state)
        try:
            client = self.client(request, state)
            summary = client.end(state["session_id"])
            if summary["status"] == "done":
                text = f"**Session summary**\n\n{summary.get('summary_text') or ''}"
            elif summary["status"] == "empty":
                text = "The session had no questions, so there is nothing to summarize."
            else:
                text = "The summary could not be written yet; it will be retried and appear in the history."
            state["chat"].append({"role": "assistant", "content": text})
            state["selected"] = state["session_id"]
            state["pending"] = None
            self._refresh_history(client, state)
            state["selected"] = state["session_id"]
            state["card"] = fmt.session_card(client.get_session(state["session_id"]))
        except Exception as exc:  # noqa: BLE001
            state["chat"].append(fmt.error_message(self.problem(exc)))
        return self.render(state)

    def export(self, file_format: str, state: dict[str, Any], request: Any = None) -> tuple:
        if not state.get("session_id"):
            state["chat"].append(fmt.error_message("Ask a question first; there is nothing to export yet."))
            return self.render(state)
        try:
            client = self.client(request, state)
            out = client.export(state["session_id"], file_format)
            self._download(client, out["files"], state)
            state["chat"].append({"role": "assistant", "content": (out.get("message") or "Your report is ready.")
                                  + "\n\nThe file is in the **Downloads** tab."})
            self._refresh_history(client, state)
        except Exception as exc:  # noqa: BLE001
            state["chat"].append(fmt.error_message(self.problem(exc)))
        return self.render(state)

    def download_result(self, file_format: str, state: dict[str, Any], request: Any = None) -> tuple:
        """CSV / Excel of the latest answer's full result (``GET …/results/{id}/download``) into Downloads."""
        rid = (state.get("details") or {}).get("result_rid")
        if not state.get("session_id") or not rid:
            state["chat"].append(fmt.error_message("Ask a question that returns a table first."))
            return self.render(state)
        try:
            got = self.client(request, state).result_download(state["session_id"], rid, file_format)
            folder = self.download_root / uuid.uuid4().hex
            folder.mkdir(parents=True)
            path = folder / download_name({"format": file_format, "file_name": got.file_name}, got.file_name)
            path.write_bytes(got.content)
            state["downloads"].append(str(path))
            state["chat"].append({"role": "assistant", "content":
                                  f"Your {'Excel' if file_format == 'xlsx' else 'CSV'} file is ready under "
                                  "**Details ▸ Downloads**."})
        except Exception as exc:  # noqa: BLE001
            state["chat"].append(fmt.error_message(self.problem(exc)))
        return self.render(state)

    def search(self, query: str, state: dict[str, Any], request: Any = None) -> tuple:
        state["query"] = (query or "").strip()
        try:
            self._refresh_history(self.client(request, state), state)
        except Exception as exc:  # noqa: BLE001
            state["card"] = f"**Problem:** {self.problem(exc)}"
        return self.render(state)

    def select(self, session_id: str | None, state: dict[str, Any], request: Any = None) -> tuple:
        state["selected"] = session_id
        if session_id:
            try:
                state["card"] = fmt.session_card(self.client(request, state).get_session(session_id))
            except Exception as exc:  # noqa: BLE001
                state["card"] = f"**Problem:** {self.problem(exc)}"
        return self.render(state)

    def resume_selected(self, state: dict[str, Any], request: Any = None) -> tuple:
        sid = state.get("selected")
        if not sid:
            state["card"] = "_Select a session first._"
            return self.render(state)
        try:
            client = self.client(request, state)
            body = client.messages(sid)
            keep = {k: state.get(k) for k in ("environment", "user", "query", "history", "selected", "card")}
            state.clear()
            state.update({**new_state(), **keep, "session_id": sid})
            state["chat"] = fmt.thread_messages(body)
            for i, m in enumerate(body.get("messages", []), start=len(state["chat"]) - len(body.get("messages", []))):
                if m["role"] == "assistant" and m.get("request_id"):
                    state["turns"][str(i)] = m["request_id"]
            if body.get("pending"):
                state["pending"] = body["pending"]
                if body["pending"].get("question") and (not state["chat"] or
                                                        state["chat"][-1]["content"] != body["pending"]["question"]):
                    state["chat"].append(fmt.terminal_message("clarification", {"question": body["pending"]}))
            ctx = client.context(sid)
            state["context"], state["compactions"] = ctx, ctx.get("compaction_count", 0)
        except Exception as exc:  # noqa: BLE001
            state["card"] = f"**Problem:** {self.problem(exc)}"
        return self.render(state, clear_input=True)

    def like(self, state: dict[str, Any], index: Any, liked: Any, request: Any = None) -> None:
        idx = index[0] if isinstance(index, (list, tuple)) else index
        rid = state.get("turns", {}).get(str(idx))
        if not rid or not state.get("session_id"):
            return
        try:
            self.client(request, state).feedback(state["session_id"], rid, 1 if liked is True else -1)
        except Exception as exc:  # noqa: BLE001
            log.info("feedback not stored: %s", type(exc).__name__)


# ------------------------------------------------------------------------------------ layout
def build(settings: Settings, controller: UiController | None = None) -> gr.Blocks:
    ui = controller or UiController(settings)
    with gr.Blocks(title=settings.UI_TITLE, analytics_enabled=False, delete_cache=(3600, 3600)) as demo:
        state = gr.State(new_state())
        # Copilot / Claude-style layout: history on the left, one centred conversation column with the
        # composer under it; answers show their table inline; everything technical sits in collapsed panels.
        with gr.Sidebar(label="History", open=True, width=320, elem_classes=["side"]):
            new_btn = gr.Button("+ New chat", variant="primary")
            query = gr.Textbox(placeholder="Search past conversations", show_label=False, container=False)
            history = gr.Radio(choices=[], label="Recent", info="✓ final · ◐ provisional · ○ summary pending",
                               elem_classes=["history"])
            with gr.Accordion("Selected conversation", open=True):
                card = gr.Markdown(buttons=["copy"])
                resume_btn = gr.Button("Resume this conversation", size="sm")
            meter = gr.Markdown(elem_classes=["context-meter"])
            with gr.Accordion("Connection & diagnostics", open=False):
                env_picker = gr.Dropdown(choices=list(ui.s.env_urls()), value="Local", label="Environment",
                                         info="Local / Dev / Prod")
                connect_btn = gr.Button("Connect", variant="secondary", size="sm")
                api_activity = gr.Markdown("_Select an environment and click **Connect**._",
                                           elem_classes=["api-activity"])
        with gr.Column(elem_classes=["main-col"]):
            header = gr.Markdown(elem_classes=["app-header"])
            chatbot = gr.Chatbot(
                label="Chat", show_label=False, height=640, layout="bubble", buttons=["copy", "copy_all"],
                editable="user",
                elem_classes=["chat"], group_consecutive_messages=False,
                placeholder="### How can I help with pricing today?\n"
                            "Ask about agreement prices, customers, revenue, margins or discounts. "
                            "I answer from the documented Gold Layer data and show the table under the answer.",
                examples=[{"text": q, "display_text": label} for label, q in fmt.STARTER_QUESTIONS])
            with gr.Row(elem_classes=["options"]):
                option_buttons = [gr.Button(visible=False, size="sm", variant="secondary")
                                  for _ in range(MAX_OPTIONS)]
            with gr.Group(elem_classes=["composer"]):
                with gr.Row(equal_height=True):
                    msg = gr.Textbox(placeholder="Ask a pricing question, or: “explain that”, “key points”, "
                                                 "“draft an email to my manager”…",
                                     show_label=False, scale=8, container=False, lines=1, max_lines=6)
                    send_btn = gr.Button("Send", variant="primary", scale=1, min_width=90)
                    stop_btn = gr.Button("Stop", variant="stop", scale=1, min_width=90, visible=False)
            with gr.Row(elem_classes=["actions"]):
                ppt_btn = gr.Button("Export PPT", size="sm")
                pdf_btn = gr.Button("Export PDF", size="sm")
                end_btn = gr.Button("End session", size="sm")
            with gr.Accordion("More example questions", open=False):
                gr.Examples(examples=fmt.EXAMPLE_QUESTIONS, inputs=[msg], label=None)
            with gr.Accordion("Details: full results, SQL, data sources and diagnostics", open=False,
                              elem_classes=["details"]):
                with gr.Tabs():
                    with gr.Tab("Results"):
                        results = gr.Dataframe(interactive=False, wrap=True, max_height=420)
                        results_note = gr.Markdown()
                        with gr.Row():
                            csv_btn = gr.Button("Download CSV", size="sm")
                            xlsx_btn = gr.Button("Download Excel", size="sm")
                    with gr.Tab("SQL"):
                        sql = gr.Code(language="sql", interactive=False, label="T-SQL")
                    with gr.Tab("Data sources & rules"):
                        trace = gr.Markdown()
                    with gr.Tab("API calls"):
                        calls = gr.Markdown()
                    with gr.Tab("Request logs"):
                        request_picker = gr.Dropdown(
                            label="Request in this chat", choices=[], interactive=True,
                            info="Each ask gets a UUID (req …). Pick one to inspect its JSON log.")
                        request_log = gr.Code(language="json", interactive=False, label="Application log JSON")
                    with gr.Tab("Downloads"):
                        downloads = gr.File(file_count="multiple", interactive=False, label="Files")

        outputs = [chatbot, state, msg, *option_buttons, results, results_note, sql, trace, calls,
                   request_picker, request_log, downloads, meter, history, card, header, env_picker,
                   api_activity]

        def load(st, request: gr.Request):
            return ui.load(st, request)

        def send(text, st, request: gr.Request):
            yield from ui.send(text, st, request)

        def stop(st, request: gr.Request):
            return ui.stop(st, request)

        def edit(st, data: gr.EditData, request: gr.Request):
            yield from ui.edit(data.index, data.value, st, request)

        def show_running():
            return gr.update(visible=False), gr.update(visible=True)

        def show_idle():
            return gr.update(visible=True), gr.update(visible=False)

        def change_env(env, st, request: gr.Request):
            return ui.change_env(env, st, request)

        def connect(env, st, request: gr.Request):
            return ui.connect(env, st, request)

        def clarify_handler(i: int):
            def handler(st, request: gr.Request):
                yield from ui.clarify(i, st, request)
            return handler

        def new_chat(st, request: gr.Request):
            return ui.new_chat(st, request)

        def end_session(st, request: gr.Request):
            return ui.end_session(st, request)

        def export_handler(file_format: str):
            def handler(st, request: gr.Request):
                return ui.export(file_format, st, request)
            return handler

        def search(q, st, request: gr.Request):
            return ui.search(q, st, request)

        def select(sid, st, request: gr.Request):
            return ui.select(sid, st, request)

        def resume(st, request: gr.Request):
            return ui.resume_selected(st, request)

        def pick_request(rid, st, request: gr.Request):
            return ui.select_request(rid, st, request)

        def like(st, data: gr.LikeData, request: gr.Request):
            ui.like(st, data.index, data.liked, request)

        def result_file(file_format: str):
            def handler(st, request: gr.Request):
                return ui.download_result(file_format, st, request)
            return handler

        def pick_example(data: gr.SelectData):
            value = data.value
            return (value.get("text") if isinstance(value, dict) else str(value or "")) or ""

        demo.load(load, [state], outputs, api_name="load")
        # A starter chip in the empty chat asks its question straight away.
        answering = [  # every event that streams an answer; Stop cancels whichever is running
            chatbot.example_select(pick_example, None, [msg], api_name="pick_example", api_visibility="private").then(
                send, [msg, state], outputs, api_name="send_example", api_visibility="private"),
            send_btn.click(send, [msg, state], outputs, api_name="send"),
            msg.submit(send, [msg, state], outputs, api_name="submit"),
            chatbot.edit(edit, [state], outputs, api_name="edit_question", api_visibility="private"),
            *[b.click(clarify_handler(i), [state], outputs, api_name=f"clarify_{i}")
              for i, b in enumerate(option_buttons)],
        ]
        # While an answer streams, Send turns into Stop (separate listeners on the same triggers).
        for n, trigger in enumerate([chatbot.example_select, send_btn.click, msg.submit, chatbot.edit,
                                     *[b.click for b in option_buttons]]):
            trigger(show_running, None, [send_btn, stop_btn], queue=False, api_name=f"show_stop_{n}",
                    api_visibility="private")
        for n, event in enumerate(answering):
            event.then(show_idle, None, [send_btn, stop_btn], queue=False, api_name=f"show_send_{n}",
                       api_visibility="private")
        stop_btn.click(stop, [state], outputs, cancels=answering, api_name="stop").then(
            show_idle, None, [send_btn, stop_btn], queue=False, api_name="show_send_stop", api_visibility="private")
        csv_btn.click(result_file("csv"), [state], outputs, api_name="download_csv")
        xlsx_btn.click(result_file("xlsx"), [state], outputs, api_name="download_xlsx")
        new_btn.click(new_chat, [state], outputs, api_name="new_chat")
        chatbot.clear(new_chat, [state], outputs, api_visibility="private")  # the bin icon = New chat (the API session stays in history)
        end_btn.click(end_session, [state], outputs, api_name="end_session")
        ppt_btn.click(export_handler("pptx"), [state], outputs, api_name="export_pptx")
        pdf_btn.click(export_handler("pdf"), [state], outputs, api_name="export_pdf")
        query.submit(search, [query, state], outputs, api_name="search")
        history.input(select, [history, state], outputs, api_name="select_session")
        resume_btn.click(resume, [state], outputs, api_name="resume_session")
        request_picker.input(pick_request, [request_picker, state], outputs, api_name="select_request")
        env_picker.change(change_env, [env_picker, state], outputs, api_name="change_env")
        connect_btn.click(connect, [env_picker, state], outputs, api_name="connect")
        chatbot.like(like, [state], None, api_name="like")
    demo.queue(default_concurrency_limit=8)
    return demo


def launch_kwargs(settings: Settings) -> dict[str, Any]:
    """``share`` is always off: a public Gradio link would expose pricing data (plan_ui.md §7, SEC-10)."""
    return {"server_name": settings.UI_HOST, "server_port": settings.UI_PORT, "share": False, "theme": theme(),
            "css": CSS, "show_error": False, "ssr_mode": False}


def main() -> None:  # pragma: no cover - starts a server
    from nl2sql_ui.config import get_settings

    settings = get_settings()
    build(settings).launch(**launch_kwargs(settings))
