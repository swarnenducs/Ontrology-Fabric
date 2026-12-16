"""The main flows through a running Gradio server with ``gradio_client`` (plan_ui.md §11 step 8): send ->
answer, clarify -> resume, end session -> summary listed, export -> download. The app talks to the fake API.
"""
from __future__ import annotations

import socket

import pytest
from gradio_client import Client

from nl2sql_ui.app_gradio import UiController, build, launch_kwargs
from tests.support.fake_api import OPTIONS

pytestmark = [pytest.mark.env_local, pytest.mark.gate_pr]
Q1 = "What is the agreement price for each product on agreement 0000012345?"
# gradio_client leaves out the state and the six option buttons: 11 outputs remain.
# gradio_client hides gr.State and the hidden option buttons, so the visible order is:
# chatbot, msg, results, note, sql, trace, calls, request_picker, request_log, downloads, meter, history, card, ...
CHAT, RESULTS, TRACE, DOWNLOADS, HISTORY, CARD = 0, 2, 5, 9, 11, 12


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def running(local_settings, fake_api, tmp_path):
    settings = local_settings.model_copy(update={"UI_PORT": free_port()})
    ctl = UiController(settings, transport=fake_api.transport(), download_root=tmp_path / "downloads")
    demo = build(settings, ctl)
    kwargs = launch_kwargs(settings)
    demo.launch(**kwargs, prevent_thread_lock=True, quiet=True)
    client = Client(f"http://127.0.0.1:{settings.UI_PORT}/", verbose=False)
    yield client
    client.close()
    demo.close()


def texts(chat) -> list[str]:
    """Gradio 6 returns each message's content as a list of parts ({"type": "text", "text": ...})."""
    out = []
    for m in chat:
        c = m["content"]
        out.append(c if isinstance(c, str) else "".join(p.get("text", "") for p in c if isinstance(p, dict)))
    return out


def test_send_clarify_end_and_export_over_gradio(running: Client, fake_api) -> None:
    running.predict(api_name="/load")
    job = running.submit(Q1, api_name="/send")
    frames = job.outputs()
    out = job.result()
    assert len(frames) >= 3  # streamed: progress frames before the answer
    answer = texts(out[CHAT])[-1]
    assert answer.startswith("3 products are priced on agreement 0000012345.")
    assert "class='req-tag'" in answer  # the request id is a small footer tag, not a title box
    table = out[RESULTS]["value"]
    assert table["headers"] == ["AGREEMENT_PROD_NUM", "AGREEMENT_DERIVED_EA_AMOUNT"]
    assert len(table["data"]) == 3 and "dbo.fact_agreement_item" in out[TRACE]

    out = running.predict("What's the price of SKU 12345?", api_name="/send")
    assert texts(out[CHAT])[-1].startswith("Which price do you mean?")
    out = running.predict(api_name="/clarify_1")
    assert texts(out[CHAT])[-3] == OPTIONS[1] and texts(out[CHAT])[-1].startswith("3 products")

    out = running.predict(api_name="/export_pdf")
    assert out[DOWNLOADS] and str(out[DOWNLOADS][0]).endswith(".pdf")

    out = running.predict(api_name="/end_session")
    assert texts(out[CHAT])[-1].startswith("**Session summary**")
    assert out[HISTORY] and "Final summary" in out[CARD]


def test_share_is_never_on(local_settings) -> None:
    assert launch_kwargs(local_settings)["share"] is False


def test_the_chat_bin_icon_starts_a_new_chat(local_settings, fake_api, tmp_path) -> None:
    """Gradio's bin icon clears only the screen; it is wired to New chat so the screen and the API agree."""
    ctl = UiController(local_settings, transport=fake_api.transport(), download_root=tmp_path)
    demo = build(local_settings, ctl)
    cfg = demo.get_config_file()
    chat_id = next(c["id"] for c in cfg["components"] if c.get("type") == "chatbot")
    new_chat = next(d for d in cfg["dependencies"] if d.get("api_name") == "new_chat")
    clear = [d for d in cfg["dependencies"] if [chat_id, "clear"] in [list(t) for t in d["targets"]]]
    assert len(clear) == 1 and clear[0]["outputs"] == new_chat["outputs"]
