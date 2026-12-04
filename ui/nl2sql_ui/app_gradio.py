"""The Gradio app (plan_ui.md §4 – §6): history sidebar, chat with progress steps and clarification buttons,
details tabs (Results / SQL / Grounding trace / API calls / Downloads), exports, feedback, End session, New chat and the
context meter. It talks only to the REST API (``api_client``); downloads come through the API's owner-checked
``/v1/exports/{file_id}`` route into a private temp folder, never through ``allowed_paths``.

    python -m nl2sql_ui            # http://UI_HOST:UI_PORT (share is always off)

Every handler updates the per-browser ``state`` and redraws the screen from it (``UiController.render``), so
the handlers are plain Python and are tested without a browser.
"""
from __future__ import annotations

import copy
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
            "api_ok": None, "mcp_ok": None}


def empty_details() -> dict[str, Any]:
    return {"headers": [], "rows": [], "note": "", "sql": "", "trace": "_Ask a question to see what the answer is "
                                                                        "based on._",
            "calls": "_Ask a question to see the underlying API calls._"}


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
    def client(self, request: Any) -> ApiClient:
        try:
            ident = resolve(self.s, request, self.dev_tokens)
        except NotSignedIn as exc:
            raise UiProblem(self._sign_in()) from exc
        return ApiClient(self.s.API_BASE_URL, ident.token, timeout_s=self.s.API_TIMEOUT_S, transport=self.transport,
                         on_auth_failure=ident.renew)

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

    def render(self, state: dict[str, Any], *, clear_input: bool = False) -> tuple:
        d = state["details"]
        pending = state.get("pending") or {}
        options = [str(o) for o in (pending.get("options") or [])][:MAX_OPTIONS]
        buttons = [gr.update(value=options[i], visible=True) if i < len(options) else gr.update(visible=False)
                   for i in range(MAX_OPTIONS)]
        env = (state.get("environment") or ("local" if self.s.is_local else "azure")).upper()
        sub = []
        if state.get("user"):
            sub.append(f"signed in as {state['user']}")
        if state.get("session_id"):
            sub.append(f"session {state['session_id'][:8]}")
        if state.get("as_of"):
            sub.append(f"as of {state['as_of']}")
        status = fmt.status_pills(api_ok=state.get("api_ok"), mcp_ok=state.get("mcp_ok"))
        header = (f"## {self.s.UI_TITLE} <span class='env-badge'>{env}</span>\n"
                  f"{' · '.join(sub) if sub else 'Ask a question about the Gold layer.'}\n"
                  f"{status}")
        return (
            copy.deepcopy(state["chat"]), state, gr.update(value="") if clear_input else gr.update(), *buttons,
            gr.update(value={"headers": d["headers"], "data": d["rows"]} if d["headers"] else None),
            d["note"], d["sql"], d["trace"], d.get("calls") or "", list(state["downloads"]) or None,
            fmt.context_meter(state.get("context")),
            gr.update(choices=state["history"], value=state.get("selected")), state["card"], header,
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

    def _apply_calls(self, client: ApiClient, state: dict[str, Any], data: dict[str, Any]) -> None:
        """Fill the API calls tab from the SSE event, falling back to the persisted turn log."""
        calls = list(data.get("calls") or [])
        latency_ms = None
        if data.get("request_id") and state.get("session_id"):
            try:
                turn = client.turn(state["session_id"], data["request_id"])
                if not calls:
                    calls = list(turn.get("calls") or [])
                latency_ms = turn.get("latency_ms")
            except ApiError:
                pass
        state.setdefault("details", empty_details())["calls"] = fmt.calls_markdown(calls, latency_ms=latency_ms)

    def _details(self, client: ApiClient, state: dict[str, Any], data: dict[str, Any]) -> None:
        from nl2sql_ui.renderers import details_from_blocks, envelope_from_event

        payload = envelope_from_event("answer", data) or {}
        trace = data.get("trace") or payload.get("grounding_trace") or {}
        d = empty_details()
        d["trace"] = fmt.trace_markdown(trace, state.get("environment") or "local")
        d["sql"] = trace.get("sql") or ""
        preview = details_from_blocks(payload.get("blocks"))
        if preview.get("headers") is not None:
            d.update(headers=preview["headers"], rows=preview["rows"] or [], note=preview.get("note") or "")
        if data.get("status") == "answered" and (trace.get("row_count") is not None or preview.get("headers")):
            try:
                res = client.result(state["session_id"], data["request_id"], limit=self.s.UI_MAX_TABLE_ROWS)
            except ApiError:
                res = None
            if res is not None:
                d.update(headers=res.get("columns") or d["headers"], rows=res.get("rows") or d["rows"],
                         note=fmt.results_note(res), sql=res.get("sql") or d["sql"])
                state["as_of"] = res.get("data_through") or res.get("as_of") or state.get("as_of")
        if payload.get("as_of"):
            state["as_of"] = payload["as_of"] or state.get("as_of")
        state["details"] = d
        self._apply_calls(client, state, data)

    # ------------------------------------------------------------------ events
    def load(self, state: dict[str, Any] | None, request: Any = None) -> tuple:
        state = state or new_state()
        try:
            client = self.client(request)
            self._refresh_status(client, state)
            me = client.me()
            state["environment"], state["user"] = me["environment"], me["user_id"]
            self._refresh_history(client, state)
        except Exception as exc:  # noqa: BLE001 - shown to the user
            if state.get("api_ok") is None:
                state["api_ok"], state["mcp_ok"] = False, False
            state["chat"].append(fmt.error_message(self.problem(exc)))
        return self.render(state)

    def send(self, text: str, state: dict[str, Any], request: Any = None) -> Iterator[tuple]:
        text = (text or "").strip()
        if not text:
            yield self.render(state)
            return
        state["chat"].append(fmt.user_message(text))
        progress_at = len(state["chat"])
        state["chat"].append(fmt.progress_message([], done=False))
        labels: list[str] = []
        resuming = state.get("pending") is not None
        state["pending"] = None
        yield self.render(state, clear_input=True)
        try:
            client = self.client(request)
            if not state.get("session_id"):
                state["session_id"] = client.create_session(title=text[:200])["session_id"]
            stream = client.resume(state["session_id"], text) if resuming else client.send(state["session_id"], text)
            for event, data in stream:
                if event == "progress":
                    labels.append(data["label"])
                    state["chat"][progress_at] = fmt.progress_message(labels, done=False)
                    yield self.render(state)
                elif event in TERMINAL:
                    state["chat"][progress_at] = fmt.progress_message(labels, done=True)
                    state["chat"].append(fmt.terminal_message(event, data))
                    if data.get("request_id"):
                        state["turns"][str(len(state["chat"]) - 1)] = data["request_id"]
                    if event == "clarification":
                        state["pending"] = data.get("question") or {}
                    if event == "answer":
                        self._details(client, state, data)
                        self._download(client, data.get("files") or [], state)
                    else:
                        self._apply_calls(client, state, data)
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
        yield self.render(state)

    def clarify(self, index: int, state: dict[str, Any], request: Any = None) -> Iterator[tuple]:
        options = (state.get("pending") or {}).get("options") or []
        if index >= len(options):
            yield self.render(state)
            return
        yield from self.send(str(options[index]), state, request)

    def new_chat(self, state: dict[str, Any], request: Any = None) -> tuple:
        keep = {k: state.get(k) for k in ("environment", "user", "query", "history", "selected", "card",
                                          "api_ok", "mcp_ok")}
        state = {**new_state(), **keep}
        try:
            client = self.client(request)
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
            client = self.client(request)
            summary = client.end(state["session_id"])
            if summary["status"] == "done":
                text = f"**Session summary**\n\n{summary.get('summary_text') or ''}"
            elif summary["status"] == "empty":
                text = "The session had no questions, so there is nothing to summarize."
            else:
                text = "The summary could not be written yet; it will be retried and appear in the history."
            state["chat"].append({"role": "assistant", "content": text, "metadata": {"title": "Session ended"}})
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
            client = self.client(request)
            out = client.export(state["session_id"], file_format)
            self._download(client, out["files"], state)
            state["chat"].append({"role": "assistant", "content": (out.get("message") or "Your report is ready.")
                                  + "\n\nThe file is in the **Downloads** tab.", "metadata": {"title": "Export"}})
            self._refresh_history(client, state)
        except Exception as exc:  # noqa: BLE001
            state["chat"].append(fmt.error_message(self.problem(exc)))
        return self.render(state)

    def search(self, query: str, state: dict[str, Any], request: Any = None) -> tuple:
        state["query"] = (query or "").strip()
        try:
            self._refresh_history(self.client(request), state)
        except Exception as exc:  # noqa: BLE001
            state["card"] = f"⚠️ {self.problem(exc)}"
        return self.render(state)

    def select(self, session_id: str | None, state: dict[str, Any], request: Any = None) -> tuple:
        state["selected"] = session_id
        if session_id:
            try:
                state["card"] = fmt.session_card(self.client(request).get_session(session_id))
            except Exception as exc:  # noqa: BLE001
                state["card"] = f"⚠️ {self.problem(exc)}"
        return self.render(state)

    def resume_selected(self, state: dict[str, Any], request: Any = None) -> tuple:
        sid = state.get("selected")
        if not sid:
            state["card"] = "_Select a session first._"
            return self.render(state)
        try:
            client = self.client(request)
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
            state["card"] = f"⚠️ {self.problem(exc)}"
        return self.render(state, clear_input=True)

    def like(self, state: dict[str, Any], index: Any, liked: Any, request: Any = None) -> None:
        idx = index[0] if isinstance(index, (list, tuple)) else index
        rid = state.get("turns", {}).get(str(idx))
        if not rid or not state.get("session_id"):
            return
        try:
            self.client(request).feedback(state["session_id"], rid, 1 if liked is True else -1)
        except Exception as exc:  # noqa: BLE001
            log.info("feedback not stored: %s", type(exc).__name__)


# ------------------------------------------------------------------------------------ layout
def build(settings: Settings, controller: UiController | None = None) -> gr.Blocks:
    ui = controller or UiController(settings)
    with gr.Blocks(title=settings.UI_TITLE, analytics_enabled=False, delete_cache=(3600, 3600)) as demo:
        state = gr.State(new_state())
        with gr.Sidebar(label="History", open=True, width=340):
            new_btn = gr.Button("+ New chat", variant="primary")
            query = gr.Textbox(placeholder="Search summaries", show_label=False, container=False)
            history = gr.Radio(choices=[], label="Sessions", info="✓ final · ◐ provisional · ⏳ summary pending")
            gr.Markdown("**Selected session**")
            card = gr.Markdown(buttons=["copy"])
            resume_btn = gr.Button("Resume this session")
            meter = gr.Markdown(elem_classes=["context-meter"])
        header = gr.Markdown(elem_classes=["app-header"])
        chatbot = gr.Chatbot(label="Chat", height=520, layout="bubble", buttons=["copy", "copy_all"],
                             placeholder="Ask about prices, revenue, margins or contracts on the Gold layer.")
        with gr.Row():
            option_buttons = [gr.Button(visible=False, size="sm", variant="secondary") for _ in range(MAX_OPTIONS)]
        with gr.Row():
            msg = gr.Textbox(placeholder="Ask a question…", show_label=False, scale=6, container=False)
            send_btn = gr.Button("Send", variant="primary", scale=1)
        with gr.Row():
            ppt_btn = gr.Button("Export PPT", size="sm")
            pdf_btn = gr.Button("Export PDF", size="sm")
            end_btn = gr.Button("End session", size="sm", variant="stop")
        gr.Examples(examples=fmt.EXAMPLE_QUESTIONS, inputs=[msg], label="Examples")
        with gr.Tabs():
            with gr.Tab("Results"):
                results = gr.Dataframe(interactive=False, wrap=True, max_height=420)
                results_note = gr.Markdown()
            with gr.Tab("SQL"):
                sql = gr.Code(language="sql", interactive=False, label="T-SQL")
            with gr.Tab("Grounding trace"):
                trace = gr.Markdown()
            with gr.Tab("API calls"):
                calls = gr.Markdown()
            with gr.Tab("Downloads"):
                downloads = gr.File(file_count="multiple", interactive=False, label="Exported files")

        outputs = [chatbot, state, msg, *option_buttons, results, results_note, sql, trace, calls, downloads, meter,
                   history, card, header]

        def load(st, request: gr.Request):
            return ui.load(st, request)

        def send(text, st, request: gr.Request):
            yield from ui.send(text, st, request)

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

        def like(st, data: gr.LikeData, request: gr.Request):
            ui.like(st, data.index, data.liked, request)

        demo.load(load, [state], outputs, api_name="load")
        send_btn.click(send, [msg, state], outputs, api_name="send")
        msg.submit(send, [msg, state], outputs, api_name="submit")
        for i, b in enumerate(option_buttons):
            b.click(clarify_handler(i), [state], outputs, api_name=f"clarify_{i}")
        new_btn.click(new_chat, [state], outputs, api_name="new_chat")
        chatbot.clear(new_chat, [state], outputs, api_visibility="private")  # the bin icon = New chat (the API session stays in history)
        end_btn.click(end_session, [state], outputs, api_name="end_session")
        ppt_btn.click(export_handler("pptx"), [state], outputs, api_name="export_pptx")
        pdf_btn.click(export_handler("pdf"), [state], outputs, api_name="export_pdf")
        query.submit(search, [query, state], outputs, api_name="search")
        history.input(select, [history, state], outputs, api_name="select_session")
        resume_btn.click(resume, [state], outputs, api_name="resume_session")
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
