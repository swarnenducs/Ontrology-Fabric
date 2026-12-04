"""Extensive method-to-method flow logging."""
from __future__ import annotations

import logging

from nl2sql_api.graph import flow_logging as fl


def test_flow_steps_emit_arrows_when_enabled(caplog) -> None:
    fl.begin_turn(request_id="abc123", enabled=True)
    with caplog.at_level(logging.INFO, logger="nl2sql_api.flow"):
        fl.step("manage_context")
        fl.step("build_turn_context")
        fl.step("intent_router")
        with fl.nested("INTENT_ROUTER_PROMPT", kind="llm"):
            pass
    chain = fl.end_turn()
    text = "\n".join(r.message for r in caplog.records if r.name == "nl2sql_api.flow")
    assert "manage_context --> build_turn_context" in text
    assert "intent_router --> llm/INTENT_ROUTER_PROMPT" in text
    assert fl.format_chain(chain).startswith("manage_context --> build_turn_context --> intent_router")


def test_flow_silent_when_disabled(caplog) -> None:
    fl.begin_turn(request_id="x", enabled=False)
    with caplog.at_level(logging.INFO, logger="nl2sql_api.flow"):
        fl.step("manage_context")
        fl.step("intent_router")
    fl.end_turn()
    assert not [r for r in caplog.records if r.name == "nl2sql_api.flow"]


def test_extensive_logging_setting_on(local_settings) -> None:
    from nl2sql_api.config import Settings

    s = local_settings.model_copy(update={"EXTENSIVE_LOGGING": True})
    assert s.EXTENSIVE_LOGGING is True
    # Env alias EXTENSE_LOGGING (without the field name present).
    raw = {k: v for k, v in local_settings.model_dump().items() if k != "EXTENSIVE_LOGGING"}
    raw["EXTENSE_LOGGING"] = True
    assert Settings.model_validate(raw).EXTENSIVE_LOGGING is True
