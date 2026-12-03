"""Conversation history: what the prompts see and how it is compacted (plan.md §9.4).

Every message carries the ``request_id`` of its turn in ``additional_kwargs``, so a turn (question,
clarification exchanges, answer) is kept or dropped as a whole.

* ``history_window`` is what goes to a prompt: the running summary plus the newest messages that fit in
  ``CONTEXT_MAX_TOKENS``. It is applied on every call, so the budget holds even when compaction failed (CM-12,
  CM-20).
* ``plan_compaction`` decides which whole turns to fold into the summary: all but the last
  ``CONTEXT_KEEP_TURNS`` (kept verbatim, CM-13).
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Sequence

from langchain_core.messages import AnyMessage, HumanMessage

from nl2sql_api.graph.tokens import TokenCounter


def request_id_of(message: AnyMessage) -> str | None:
    return (message.additional_kwargs or {}).get("request_id")


def text_of(message: AnyMessage) -> str:
    content = message.content
    return content if isinstance(content, str) else str(content)


def role_of(message: AnyMessage) -> str:
    return "user" if isinstance(message, HumanMessage) else "assistant"


def as_turns(messages: Sequence[AnyMessage]) -> list[dict[str, str]]:
    return [{"role": role_of(m), "content": text_of(m)} for m in messages]


def group_by_turn(messages: Sequence[AnyMessage]) -> list[tuple[str | None, list[AnyMessage]]]:
    groups: list[tuple[str | None, list[AnyMessage]]] = []
    for m in messages:
        rid = request_id_of(m)
        if groups and groups[-1][0] == rid:
            groups[-1][1].append(m)
        else:
            groups.append((rid, [m]))
    return groups


def history_tokens(counter: TokenCounter, summary: str | None, messages: Sequence[AnyMessage]) -> int:
    return counter.history(summary, (text_of(m) for m in messages))


def history_window(counter: TokenCounter, summary: str | None, messages: Sequence[AnyMessage],
                   budget: int, *, exclude_ids: frozenset[str] = frozenset()) -> tuple[str, list[dict[str, str]]]:
    """The summary and the newest messages that fit in ``budget`` tokens together (oldest dropped first)."""
    summary = summary or ""
    left = budget - counter.count(summary)
    if left < 0:  # a summary larger than the budget is cut, never sent whole
        return counter.truncate(summary, budget), []
    picked: list[AnyMessage] = []
    for m in reversed([m for m in messages if m.id not in exclude_ids]):
        cost = counter.count(text_of(m))
        if cost > left:
            break
        picked.append(m)
        left -= cost
    return summary, as_turns(list(reversed(picked)))


@dataclass(frozen=True)
class CompactionPlan:
    dropped: list[AnyMessage]
    kept: list[AnyMessage]
    covered_through_request_id: str | None


def plan_compaction(messages: Sequence[AnyMessage], keep_turns: int) -> CompactionPlan | None:
    groups = group_by_turn(messages)
    if len(groups) <= keep_turns:
        return None
    dropped = [m for _, ms in groups[:-keep_turns] for m in ms]
    kept = [m for _, ms in groups[-keep_turns:] for m in ms]
    return CompactionPlan(dropped, kept, groups[-keep_turns - 1][0])


def compaction_payload(counter: TokenCounter, previous_summary: str | None, dropped: Sequence[AnyMessage],
                       target_tokens: int, budget: int) -> dict[str, Any]:
    """Input of CONTEXT_COMPACTION_PROMPT, itself within the budget (CM-12): if the turns to fold are larger
    than the budget, the oldest of them are left out."""
    summary, turns = history_window(counter, previous_summary, dropped, budget)
    return {"previous_summary": summary, "turns": turns, "target_tokens": target_tokens}
