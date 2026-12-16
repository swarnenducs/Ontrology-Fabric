"""Run a registered prompt against a chat model and return its validated structured output.

``PromptRunner.invoke(prompt_name, payload, output_model=None)`` is the interface every workflow node uses;
the test stub (``tests/support/stub_llm.StubLLM``) implements the same signature, so nodes run unchanged
against the stub or a real model.
"""
from __future__ import annotations

import logging
import time
from typing import TYPE_CHECKING, Any, Protocol

from pydantic import BaseModel, ValidationError

from nl2sql_api.prompts.prompt_registry import PromptSpec, get_prompt

if TYPE_CHECKING:
    from nl2sql_api.config import Settings

log = logging.getLogger(__name__)


class StructuredLLM(Protocol):
    def invoke(self, prompt_name: str, payload: Any, output_model: type | None = None) -> Any: ...
    async def ainvoke(self, prompt_name: str, payload: Any, output_model: type | None = None) -> Any: ...


class StructuredOutputError(RuntimeError):
    """The model answered, but not in the shape of the prompt's output model."""

    def __init__(self, prompt_name: str, detail: str) -> None:
        super().__init__(f"{prompt_name}: structured output did not validate: {detail}")
        self.prompt_name = prompt_name


class PromptRunner:
    def __init__(self, chat_model, *, prompts: dict[str, PromptSpec] | None = None) -> None:
        self.chat_model = chat_model
        self._prompts = prompts
        self._structured: dict[str, Any] = {}
        self._tools_bound: dict[tuple, Any] = {}

    def _spec(self, name: str) -> PromptSpec:
        return self._prompts[name] if self._prompts is not None else get_prompt(name)

    def _bound(self, spec: PromptSpec, output_model: type | None):
        if output_model is not None and output_model is not spec.output_model:
            raise TypeError(f"{spec.name} returns {spec.output_model.__name__}, not {output_model.__name__}")
        if spec.name not in self._structured:
            self._structured[spec.name] = self.chat_model.with_structured_output(spec.output_model)
        return self._structured[spec.name]

    @staticmethod
    def _validate(spec: PromptSpec, raw: Any) -> BaseModel:
        if isinstance(raw, spec.output_model):
            return raw
        try:
            return spec.output_model.model_validate(raw.model_dump() if isinstance(raw, BaseModel) else raw)
        except ValidationError as exc:
            raise StructuredOutputError(spec.name, str(exc.errors(include_url=False)[:3])) from exc

    def invoke(self, prompt_name: str, payload: Any, output_model: type | None = None) -> BaseModel:
        spec = self._spec(prompt_name)
        bound = self._bound(spec, output_model)
        # Messages come from the external .md pack via ChatPromptTemplate / Jinja render.
        messages = spec.format_messages(dict(payload))
        start = time.perf_counter()
        try:
            raw = bound.invoke(messages)
        except ValidationError as exc:  # some providers validate inside with_structured_output
            raise StructuredOutputError(spec.name, str(exc.errors(include_url=False)[:3])) from exc
        out = self._validate(spec, raw)
        log.info("prompt %s v%s answered in %.0f ms", spec.name, spec.version, (time.perf_counter() - start) * 1000)
        return out

    async def ainvoke(self, prompt_name: str, payload: Any, output_model: type | None = None) -> BaseModel:
        spec = self._spec(prompt_name)
        bound = self._bound(spec, output_model)
        try:
            raw = await bound.ainvoke(spec.format_messages(dict(payload)))
        except ValidationError as exc:
            raise StructuredOutputError(spec.name, str(exc.errors(include_url=False)[:3])) from exc
        return self._validate(spec, raw)


    def step(self, prompt_name: str, payload: Any, history: list[Any], tools: list[Any]) -> Any:
        """One tool-calling step of an agent: the pack's messages, then the agent's history so far.

        The model must call a tool (``tool_choice="any"``), so an agent always ends through its finish tool.
        Returns the model's ``AIMessage`` (with ``tool_calls``).
        """
        spec = self._spec(prompt_name)
        key = (prompt_name, tuple(getattr(t, "name", str(t)) for t in tools))
        if key not in self._tools_bound:
            self._tools_bound[key] = self.chat_model.bind_tools(tools, tool_choice="any")
        start = time.perf_counter()
        out = self._tools_bound[key].invoke([*spec.format_messages(dict(payload)), *history])
        log.info("prompt %s v%s step answered in %.0f ms", spec.name, spec.version, (time.perf_counter() - start) * 1000)
        return out


def runner_from_settings(settings: Settings) -> PromptRunner:
    from nl2sql_api.llm.factory import chat_model

    return PromptRunner(chat_model(settings))
