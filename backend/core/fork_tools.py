"""One policy boundary for disposable harness tools, independent of foreground Turns."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

from loguru import logger

from tools.catalog import normalize_tool_name


# Kinds whose document writes a foreground agent reaches through tool_call: the module and the
# function that resolve such a call to the tool it names, for the allowlist check.
_UNWRAPS = {
    "artifact_review": ("core.artifact_review_fork_kind", "unwrap_review_tool"),
    "comment_side_run": ("core.comment_side_run_kind", "unwrap_side_run_tool"),
}


def unwrap_for_kind(kind, name: str, arguments: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    """The tool a call names under ``kind``'s unwrap, or the call itself for a kind without one."""
    found = _UNWRAPS.get(kind.name)
    if found is None:
        return name, arguments
    import importlib

    module, function = found
    return getattr(importlib.import_module(module), function)(name, arguments)


async def execute_fork_tool(kind, request, registry, cancel_event, name, arguments):
    """Apply the kind before dispatch; its executor owns mutation scope."""
    from core.fork_native_tools import log_tool_call
    from core.fork_runtime import ForkToolRefused
    from infra import state
    from infra.tool_result_errors import is_error_result

    if cancel_event.is_set():
        raise asyncio.CancelledError
    name = normalize_tool_name(name)
    target, _ = unwrap_for_kind(kind, name, arguments)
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
    except ForkToolRefused as refusal:
        outcome, result = "refused", str(refusal)
        return result
    except asyncio.CancelledError:
        outcome = "cancelled"
        raise
    finally:
        state._current_turn_identity.reset(turn_token)
        state._current_thread_id.reset(thread_token)
        log_tool_call(request, kind, name, arguments, outcome, result)


def over_room_reply(kind, request, result: str, used: int, tokens: int) -> str | None:
    """The short reply a Claude Code or Codex fork gets in place of ``result``, or None to send it.

    It keeps free what the Native loop keeps free, the fork's own output allowance, so the
    fork can still finish. The call's effect stands. A result no longer than the short reply is
    sent as it is, because holding it back would free nothing.
    """
    if not kind.holds_vendor_results:
        return None
    from core.token_estimation import measure_request

    excess = used + tokens - (request.target.context_window - request.max_output_tokens)
    if excess <= 0:
        return None
    reply = kind.over_room_reply(result, excess)
    short = measure_request({
        "messages": [{"role": "tool", "content": [{"type": "text", "text": reply}]}],
    }, target=request.target).tokens
    if tokens <= short:
        return None
    logger.info(
        "fork.result_held fork={} kind={} harness={} result_chars={} excess_tokens={}",
        request.fork_id, kind.name, request.target.harness, len(result), excess,
    )
    return reply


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
