"""A Native thread's last provider input, held by this process for a fork to copy exactly.

The Native loop (``core.turn_iteration``) holds it; ``core.fork_last_send`` reads it. It is dropped when the
thread's next turn runs on another harness and when the thread ends (archived, retired, deleted).
"""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, replace
from typing import Any

from core import turn_iteration_context as iteration_context


@dataclass(frozen=True, slots=True)
class LastSend:
    """A thread's last Native provider input, as this process sent it, for a fork to copy exactly.

    Once every tool result of a step is in, it is that input with the step and its results, which the next
    send starts with; a finished answer is added at the end. The token pair is the last measured call's,
    the anchor a warm fork counts its input from. Nothing outside this process holds it, so a restart
    leaves none.
    """

    messages: list[dict[str, Any]]
    tools: list[dict[str, Any]]
    reasoning_effort: str | None
    provider_input_tokens: int | None
    rendered_input_tokens: int | None


_LAST_SEND: dict[str, LastSend] = {}
# The Native turn still bound when its thread's send was dropped: it may still be draining, and must not hold
# again. At most one per thread, dropped the next time this module looks once that turn is no longer bound.
_RETIRED: dict[str, object] = {}


def last_send(thread_id: str) -> LastSend | None:
    """What this process last sent the thread's model, or None before its first Native call here."""
    _retired_turn(thread_id)
    return _LAST_SEND.get(thread_id)


def forget_last_send(thread_id: str) -> None:
    """Drop the thread's held send: its next turn runs on another harness, or the thread ended.

    The Native turn bound at this moment is retired, so a turn still draining never holds again."""
    from infra import state as runtime

    _LAST_SEND.pop(thread_id, None)
    bound = runtime._active_turns.get(thread_id)
    if bound is None:
        _RETIRED.pop(thread_id, None)
    else:
        _RETIRED[thread_id] = bound


def _retired_turn(thread_id: str) -> object | None:
    """The thread's retired turn while it is still bound; once it is not, its entry is dropped."""
    from infra import state as runtime

    retired = _RETIRED.get(thread_id)
    if retired is not None and runtime._active_turns.get(thread_id) is not retired:
        _RETIRED.pop(thread_id, None)
        return None
    return retired


def hold_last_send(state, thread_id: str, reasoning_effort: str | None, messages: list[dict[str, Any]], *,
                   turn: object) -> None:
    """Hold ``messages`` (never mutated after this) as the thread's last send, with the newest token anchor.

    Only the turn still bound to the thread holds (``turn`` is its cancel handle), and not one retired when the
    send was dropped: a turn that was unbound, replaced or retired, finishing after the thread moved on, never
    brings back a send that was dropped."""
    from infra import state as runtime

    if runtime._active_turns.get(thread_id) is not turn or _retired_turn(thread_id) is turn:
        return
    measured = iteration_context._effective_input_tokens(state.last_measured_call_usage)
    rendered = state.last_measured_rendered_input_tokens
    previous = _LAST_SEND.get(thread_id)
    if (measured is None or rendered is None) and previous is not None:
        measured, rendered = previous.provider_input_tokens, previous.rendered_input_tokens
    _LAST_SEND[thread_id] = LastSend(messages, deepcopy(state.tool_definitions), reasoning_effort, measured, rendered)


def hold_results(state, thread_id: str, *, turn: object) -> None:
    """Every tool result of the step is in: hold the input the next send starts with."""
    held = _LAST_SEND.get(thread_id)
    hold_last_send(state, thread_id, held.reasoning_effort if held else None, deepcopy(state.messages), turn=turn)


def add_answer(thread_id: str, sent: list[dict[str, Any]], content: str) -> None:
    """The model answered the held send ``sent``: add the answer to it."""
    held = _LAST_SEND.get(thread_id)
    if held is not None and held.messages is sent:
        _LAST_SEND[thread_id] = replace(held, messages=[*held.messages, {"role": "assistant", "content": content}])
