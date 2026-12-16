"""Deterministic stub LLM for unit/integration/contract tests (validation_plan.md §1).

Responses are scripted per prompt name (e.g. ``"INTENT_ROUTER_PROMPT"``) and consumed in
order. A response may be a value (returned as-is, or validated into ``output_model``), a
callable ``(prompt_name, payload) -> value``, or a failure marker from ``Fail``.
"""

from __future__ import annotations

import json
from collections import defaultdict, deque
from dataclasses import dataclass, field
from typing import Any, Callable


class StubLLMError(Exception):
    """Base class for injected failures."""


class StubLLMTimeout(StubLLMError):
    pass


class StubLLMRateLimited(StubLLMError):
    status_code = 429

    def __init__(self, retry_after_s: float = 1.0) -> None:
        super().__init__("429 Too Many Requests (injected)")
        self.retry_after_s = retry_after_s


class StubLLMMalformedOutput(StubLLMError):
    def __init__(self, raw: str) -> None:
        super().__init__("malformed structured output (injected)")
        self.raw = raw


class Fail:
    """Failure markers to put in a script."""

    TIMEOUT = "__stub_fail_timeout__"
    RATE_LIMIT = "__stub_fail_429__"
    MALFORMED_JSON = "__stub_fail_malformed__"


@dataclass
class StubCall:
    prompt_name: str
    payload: Any
    output_model: type | None


@dataclass
class StubLLM:
    """Scripted LLM. Unscripted prompts raise unless a default responder is set."""

    default: Callable[[str, Any], Any] | None = None
    calls: list[StubCall] = field(default_factory=list)
    _scripts: dict[str, deque] = field(default_factory=lambda: defaultdict(deque))

    # -- scripting --------------------------------------------------------------------
    def script(self, prompt_name: str, *responses: Any) -> "StubLLM":
        self._scripts[prompt_name].extend(responses)
        return self

    def fail_next(self, prompt_name: str, kind: str, times: int = 1) -> "StubLLM":
        self._scripts[prompt_name].extendleft([kind] * times)
        return self

    def remaining(self, prompt_name: str) -> int:
        return len(self._scripts[prompt_name])

    def calls_for(self, prompt_name: str) -> list[StubCall]:
        return [c for c in self.calls if c.prompt_name == prompt_name]

    # -- the interface the app's LLM factory will expose --------------------------------
    def invoke(self, prompt_name: str, payload: Any, output_model: type | None = None) -> Any:
        self.calls.append(StubCall(prompt_name, payload, output_model))
        queue = self._scripts[prompt_name]
        if queue:
            response = queue.popleft()
        elif self.default is not None:
            response = self.default
        else:
            raise AssertionError(f"StubLLM: no scripted response for {prompt_name!r}")

        if callable(response):
            response = response(prompt_name, payload)
        if response == Fail.TIMEOUT:
            raise StubLLMTimeout(f"{prompt_name}: timeout (injected)")
        if response == Fail.RATE_LIMIT:
            raise StubLLMRateLimited()
        if response == Fail.MALFORMED_JSON:
            raise StubLLMMalformedOutput('{"not": "valid json"')

        if output_model is None:
            return response
        if isinstance(response, output_model):
            return response
        if isinstance(response, str):
            try:
                response = json.loads(response)
            except json.JSONDecodeError as exc:
                raise StubLLMMalformedOutput(response) from exc
        return output_model.model_validate(response)

    async def ainvoke(self, prompt_name: str, payload: Any, output_model: type | None = None) -> Any:
        return self.invoke(prompt_name, payload, output_model)

    # -- agent steps (tool calling) ------------------------------------------------------
    def step(self, prompt_name: str, payload: Any, history: list[Any], tools: list[Any]) -> Any:
        """One agent step. A scripted response is the tool calls to make: ``{"name", "args"}`` or a list of
        them (or a callable ``(prompt_name, {**payload, "history": history})`` returning that)."""
        from langchain_core.messages import AIMessage

        self.calls.append(StubCall(prompt_name, {**payload, "history": list(history)}, None))
        queue = self._scripts[prompt_name]
        response = queue.popleft() if queue else self.default
        if response is None:
            raise AssertionError(f"StubLLM: no scripted step for {prompt_name!r}")
        if callable(response):
            response = response(prompt_name, {**payload, "history": list(history)})
        if response == Fail.TIMEOUT:
            raise StubLLMTimeout(f"{prompt_name}: timeout (injected)")
        if response == Fail.RATE_LIMIT:
            raise StubLLMRateLimited()
        calls = response if isinstance(response, list) else [response]
        n = len(self.calls)
        return AIMessage(content="", tool_calls=[
            {"name": c["name"], "args": dict(c.get("args") or {}), "id": f"call_{n}_{i}"} for i, c in enumerate(calls)])
