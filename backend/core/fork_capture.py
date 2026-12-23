"""Shared capture outcomes for disposable provider forks."""

from __future__ import annotations

from loguru import logger


def warm_capture_refused(thread_id: str, harness: str, reason: str) -> None:
    """Log one refusal to capture a warm source, then return no source."""
    logger.info(
        "fork warm capture refused for {} ({}): {}",
        thread_id, harness, reason,
    )
    return None


def provider_messages(messages) -> dict[str, str]:
    """Map each assistant row's id to the provider message it was part of.

    Claude Code writes one line per content block, and each is saved as its own
    row, so the calls of one parallel send sit on several rows that share one
    ``provider_message_id``. A row without one is its own message.
    """
    return {
        message.message_id: message.provider_message_id or message.message_id
        for message in messages
        if message.role == "assistant"
    }


def warm_boundary(projection, boundary):
    """Return the harness-neutral descriptor of the durable through row."""
    if boundary is None:
        return None
    matches = [
        message
        for message in projection.messages
        if message.seq == boundary.seq and message.message_id == boundary.message_id
    ]
    if len(matches) != 1:
        return None
    message = matches[0]
    if message.role not in {"user", "assistant", "tool"}:
        return None
    if message.role == "tool" and not message.tool_call_id:
        return None
    # Only the final row of a provider record group is a provable prefix cut.
    if message.provider_message_id and any(
        later.seq > message.seq
        and later.provider_message_id == message.provider_message_id
        for later in projection.messages
    ):
        return None
    assistant_step_id = (
        message.assistant_step_id
        if message.role == "tool"
        else (message.message_id if message.role == "assistant" else None)
    )
    sent_in = provider_messages(projection.messages)
    step_message = sent_in.get(assistant_step_id)
    tool_call_ids = tuple(
        str(call["id"])
        for candidate in projection.messages
        if step_message is not None and sent_in.get(candidate.message_id) == step_message
        for call in (candidate.tool_calls or ())
        if isinstance(call, dict) and isinstance(call.get("id"), str) and call["id"]
    )
    from history.types import DurableBoundaryMessage

    return DurableBoundaryMessage(
        role=message.role,
        content=message.content,
        tool_call_id=message.tool_call_id if message.role == "tool" else None,
        message_id=message.message_id,
        assistant_step_id=assistant_step_id,
        tool_call_ids=tool_call_ids,
        provider_message_id=message.provider_message_id,
    )
