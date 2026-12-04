"""Optional method-to-method flow logging (``EXTENSIVE_LOGGING`` / ``EXTENSE_LOGGING``).

When on, each graph node / LLM / MCP step is logged as::

    flow rid=…  manage_context --> build_turn_context
    flow rid=…  intent_router --> llm/INTENT_ROUTER_PROMPT

So operators can reconstruct the turn path without reading the full call_log JSON.
"""
from __future__ import annotations

import logging
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Iterator

log = logging.getLogger("nl2sql_api.flow")

_enabled: ContextVar[bool] = ContextVar("extensive_logging", default=False)
_request_id: ContextVar[str | None] = ContextVar("flow_request_id", default=None)
_last_step: ContextVar[str | None] = ContextVar("flow_last_step", default=None)
_chain: ContextVar[list[str]] = ContextVar("flow_chain", default=[])


def is_enabled() -> bool:
    return bool(_enabled.get())


def begin_turn(*, request_id: str | None, enabled: bool) -> None:
    """Reset the per-turn chain (call at the start of ``Workflow._run``)."""
    _enabled.set(bool(enabled))
    _request_id.set(request_id)
    _last_step.set(None)
    _chain.set([])


def ensure_turn(*, request_id: str | None, enabled: bool) -> None:
    """Refresh request_id after ``manage_context`` assigns it; keep the turn's enabled flag."""
    if request_id:
        _request_id.set(request_id)
    if enabled:
        _enabled.set(True)


def end_turn() -> list[str]:
    """Clear context; return the chain of steps for this turn (always, even if logging was off)."""
    chain = list(_chain.get() or [])
    _enabled.set(False)
    _request_id.set(None)
    _last_step.set(None)
    _chain.set([])
    return chain


def chain() -> list[str]:
    return list(_chain.get() or [])


def step(name: str, *, kind: str = "node") -> None:
    """Record entering ``name``. When extensive logging is on, emit ``prev --> name``."""
    label = name if kind == "node" else f"{kind}/{name}"
    prev = _last_step.get()
    rid = _request_id.get() or "-"
    trail = list(_chain.get() or [])
    trail.append(label)
    _chain.set(trail)
    _last_step.set(label)
    if not _enabled.get():
        return
    if prev:
        log.info("flow rid=%s  %s --> %s", rid, prev, label)
    else:
        log.info("flow rid=%s  (start) --> %s", rid, label)


@contextmanager
def nested(name: str, *, kind: str = "call") -> Iterator[None]:
    """Log a nested call (LLM/MCP) then restore the parent step as the chain tip."""
    parent = _last_step.get()
    step(name, kind=kind)
    try:
        yield
    finally:
        if parent is not None:
            _last_step.set(parent)


def format_chain(steps: list[str] | None = None) -> str:
    """Human-readable path: ``a --> b --> c``."""
    parts = steps if steps is not None else chain()
    return " --> ".join(parts) if parts else "(empty)"
