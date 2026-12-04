"""One policy boundary for disposable harness tools, independent of foreground Turns."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

from tools.catalog import normalize_tool_name


async def execute_fork_tool(kind, request, registry, cancel_event, name, arguments):
    """Apply the kind before dispatch; its executor owns mutation scope."""
    from core.fork_native_tools import log_tool_call
    from infra import state
    from infra.tool_result_errors import is_error_result

    if cancel_event.is_set():
        raise asyncio.CancelledError
    name = normalize_tool_name(name)
    target = name
    if kind.name == "artifact_review":
        from core.artifact_review_fork_kind import unwrap_review_tool

        target, _ = unwrap_review_tool(name, arguments)
    if target not in kind.tool_allowlist:
        log_tool_call(request, kind, name, arguments, "refused", kind.tool_refusal)
        return kind.tool_refusal
    outcome, result = "raised", None
    thread_token = state._current_thread_id.set(request.thread_id)
    turn_token = state._current_turn_identity.set(None)
    try:
        result = await kind.tool_executor(
            SimpleNamespace(tools=registry), name, arguments, cancel_event, request,
        )
        outcome = "error" if is_error_result(result) else "ok"
        return result
    except asyncio.CancelledError:
        outcome = "cancelled"
        raise
    finally:
        state._current_turn_identity.reset(turn_token)
        state._current_thread_id.reset(thread_token)
        log_tool_call(request, kind, name, arguments, outcome, result)


class ForkToolBoundary:
    """Kind policy and accounting attached to a disposable Codex session."""

    def __init__(self, kind, request, registry, cancel_event, fits):
        self.kind, self.request, self.registry = kind, request, registry
        self.cancel_event, self.fits = cancel_event, fits

    async def __call__(self, reply, usage=None):
        if self.cancel_event.is_set():
            raise asyncio.CancelledError
        if self.fits is None:
            return True
        from inspect import isawaitable

        result = self.fits(reply) if usage is None else self.fits(reply, usage)
        return await result if isawaitable(result) else result

    async def execute(self, name, arguments):
        return await execute_fork_tool(
            self.kind, self.request, self.registry, self.cancel_event, name, arguments,
        )


def allowed_definitions(definitions, kind):
    """Handle both OpenAI function definitions and Codex dynamic definitions."""
    selected = tuple(
        item for item in definitions
        if (item.get("function") or item).get("name") in kind.tool_allowlist
    )
    return definitions if isinstance(definitions, tuple) and len(selected) == len(definitions) else selected
