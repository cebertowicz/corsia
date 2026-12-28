"""Prove one exact Codex rollout boundary without loading the rollout."""

from __future__ import annotations

import json
from typing import Any, BinaryIO, Iterator

from history.types import DurableBoundaryMessage as CodexRolloutBoundary
from llm.isolated_structured import _strict_json_loads


def _payload(record: object) -> dict[str, Any] | None:
    if not isinstance(record, dict):
        return None
    payload = record.get("payload")
    return payload if isinstance(payload, dict) else None


def _response_item(record: object, *payload_types: str) -> bool:
    payload = _payload(record)
    return (
        isinstance(record, dict)
        and record.get("type") == "response_item"
        and payload is not None
        and (not payload_types or payload.get("type") in payload_types)
    )


def _token_count(record: object) -> bool:
    if not isinstance(record, dict) or record.get("type") != "event_msg":
        return False
    payload = _payload(record)
    info = payload.get("info") if payload is not None else None
    total = info.get("total_token_usage") if isinstance(info, dict) else None
    if not isinstance(total, dict) or payload is None or payload.get("type") != "token_count":
        return False
    from llm.codex_rollout_files import _RESTORED_TOKEN_FIELDS

    return all(
        type(total.get(field)) is int and total[field] >= 0
        for field in _RESTORED_TOKEN_FIELDS
    )


def _is_token_count(record: object) -> bool:
    payload = _payload(record)
    return (
        isinstance(record, dict)
        and record.get("type") == "event_msg"
        and payload is not None
        and payload.get("type") == "token_count"
    )


def _rollout_message_id(boundary: CodexRolloutBoundary) -> str | None:
    """The one id the rollout names this row by.

    Codex writes an assistant message's item id on both its ``item_completed``
    and its ``response_item`` record, so a row carrying that id is proven by it
    alone and never by CORSIA's row id.
    """
    if boundary.provider_message_id:
        return boundary.provider_message_id
    return boundary.message_id or None


# The rollout writes PascalCase item types; the live protocol uses camelCase.
_ITEM_TYPES = {
    "assistant": {"agentMessage", "AgentMessage"},
    "user": {"userMessage", "UserMessage"},
}


def _item_ids(item: dict[str, Any], role: str) -> tuple[object, ...]:
    """Ids a completed item names its row by.

    A user item also carries the ``clientUserMessageId`` CORSIA sent, which is
    the durable anchor row id (``client_id`` in the rollout).
    """
    if role != "user":
        return (item.get("id"),)
    return (item.get("id"), item.get("client_id"), item.get("clientId"))


def _message_matches(record: object, boundary: CodexRolloutBoundary) -> bool:
    expected_id = _rollout_message_id(boundary)
    if expected_id is None:
        return False
    payload = _payload(record)
    item = payload.get("item") if payload is not None else None
    if (
        isinstance(record, dict)
        and record.get("type") == "event_msg"
        and payload is not None
        and payload.get("type") == "item_completed"
        and isinstance(item, dict)
        and item.get("type") in _ITEM_TYPES.get(boundary.role, ())
        and expected_id in _item_ids(item, boundary.role)
    ):
        return True
    if not _response_item(record, "message") or payload is None:
        return False
    return payload.get("role") == boundary.role and payload.get("id") == expected_id


# How far back a row is looked for. A row Codex never wrote would otherwise have every record of the session
# parsed, once per row tried; the last send is at the file's end, so only a step larger than this is missed.
_ROLLOUT_TAIL_SCAN_BYTES = 4 * 1024 * 1024
_ROLLOUT_TAIL_BLOCK_BYTES = 16 * 1024


def _output_call_id(record: object) -> str | None:
    payload = _payload(record)
    call_id = payload.get("call_id") if payload is not None else None
    return (
        call_id
        if _response_item(record, "custom_tool_call_output", "function_call_output")
        and isinstance(call_id, str)
        and call_id
        else None
    )


def _rollout_record(line: bytes) -> dict[str, Any] | None:
    try:
        record = _strict_json_loads(line)
    except (TypeError, ValueError, json.JSONDecodeError):
        return None
    return record if isinstance(record, dict) else None


def _reverse_records(stream: BinaryIO, tail_bytes: int | None = None) -> Iterator[tuple[dict[str, Any], int]]:
    """Yield complete JSONL records backwards, from the whole rollout or only its last ``tail_bytes``."""
    stream.seek(0, 2)
    end = stream.tell()
    floor = 0 if tail_bytes is None else max(0, end - tail_bytes)
    partial_first_line = False
    if floor:
        stream.seek(floor - 1)
        partial_first_line = stream.read(1) != b"\n"

    cursor = end
    carry = b""
    while cursor > floor:
        # A line longer than a block is read in growing blocks, so it isn't re-split once per block.
        start = max(floor, cursor - max(_ROLLOUT_TAIL_BLOCK_BYTES, len(carry)))
        stream.seek(start)
        chunk = stream.read(cursor - start)
        lines = (chunk + carry).splitlines(keepends=True)
        if cursor == end and lines and not lines[-1].endswith(b"\n"):
            # The file's final line without its newline: a record a running turn is still writing,
            # which no cut reaches. Any other line without one is invalid below.
            lines.pop()
        discard_first = start > floor or partial_first_line
        discarded = lines.pop(0) if discard_first and lines else b""
        carry = discarded
        offset = start + len(discarded)
        records: list[tuple[dict[str, Any], int]] = []
        for line in lines:
            record = _rollout_record(line) if line.endswith(b"\n") else None
            if record is None:
                raise ValueError("rollout tail contains an invalid record")
            records.append((record, offset))
            offset += len(line)
        yield from reversed(records)
        cursor = start


def _expected_tool_item(record: object, boundary: CodexRolloutBoundary) -> bool:
    payload = _payload(record)
    item = payload.get("item") if payload is not None else None
    return (
        boundary.role == "tool"
        and isinstance(record, dict)
        and record.get("type") == "event_msg"
        and payload is not None
        and payload.get("type") == "item_completed"
        and isinstance(item, dict)
        and item.get("id") == boundary.tool_call_id
    )


def _response_call_id(record: object) -> str | None:
    payload = _payload(record)
    call_id = payload.get("call_id") if payload is not None else None
    return (
        call_id
        if _response_item(record, "custom_tool_call", "function_call")
        and isinstance(call_id, str)
        and call_id
        else None
    )


def _is_token_usage_record(record: object) -> bool:
    return isinstance(record, dict) and record.get("type") == "token_usage_record"


def _cut_after_step(
    following: list[tuple[dict[str, Any], int]],
    boundary: CodexRolloutBoundary,
    unanswered: set[str],
) -> int | str:
    """Cut after the whole step a tool row is in: every call's output, then the step's receipt.

    A step can hold several calls, marked done in any order; Codex writes their outputs together once all are
    done. ``unanswered`` holds the calls written before the row's own done record. Event records between are
    notices, never sent to the model. Once outputs have begun, any other response item is the next step's, so
    this step's receipt was never written.
    """
    outputs_begun = False
    for index, (record, _offset) in enumerate(following):
        if _is_token_count(record):
            return "tool_output_missing" if unanswered else _cut_after_boundary(following[index:], boundary)
        answered = _output_call_id(record)
        if answered is not None:
            unanswered.discard(answered)
            outputs_begun = True
        elif _response_item(record):
            if outputs_begun:
                break
            called = _response_call_id(record)
            if called is not None:
                unanswered.add(called)
    return "tool_output_missing" if unanswered else f"receipt_missing:{boundary.role}"


def _cut_after_boundary(
    following: list[tuple[dict[str, Any], int]],
    boundary: CodexRolloutBoundary,
) -> int | str:
    receipt_seen = False
    for record, offset in following:
        if not receipt_seen and _is_token_usage_record(record):
            continue
        if _is_token_count(record):
            if not _token_count(record):
                return f"receipt_invalid:{boundary.role}"
            receipt_seen = True
            continue
        if not receipt_seen:
            return f"receipt_missing:{boundary.role}"
        return offset
    return f"receipt_missing:{boundary.role}"


def codex_rollout_boundary_cut(
    stream: BinaryIO,
    boundary: CodexRolloutBoundary,
) -> int | str:
    """Return a proven bounded-tail prefix, or the reason it stays cold.

    Reasons are content-free: ``boundary_invalid``,
    ``boundary_outside_tail:<role>``, ``boundary_not_found:<role>``,
    ``receipt_missing:<role>``, ``receipt_invalid:<role>``,
    ``tool_output_missing``, ``rollout_tail_invalid``, ``rollout_unreadable``.
    """
    if (
        boundary.role not in {"user", "assistant", "tool"}
        or not isinstance(boundary.content, str)
        or (boundary.role == "tool" and not boundary.tool_call_id)
        or (boundary.role != "tool" and not boundary.message_id)
    ):
        return "boundary_invalid"

    following: list[tuple[dict[str, Any], int]] = []
    in_step = False  # The tool row's done record is found; its step's calls are being read.
    answered: set[str] = set()
    unanswered: set[str] = set()
    try:
        stream.seek(0, 2)
        boundary_outside_tail = stream.tell() > _ROLLOUT_TAIL_SCAN_BYTES
        for record, offset in _reverse_records(stream, _ROLLOUT_TAIL_SCAN_BYTES):
            if in_step:
                called, output = _response_call_id(record), _output_call_id(record)
                if output is not None:
                    answered.add(output)
                elif called is not None and called not in answered:
                    unanswered.add(called)
                elif (answered or unanswered) and (_is_token_count(record) or _is_user_message(record)):
                    return _cut_after_step(list(reversed(following)), boundary, unanswered)
                continue
            if boundary.role == "tool" and _expected_tool_item(record, boundary):
                in_step = True
                continue
            if boundary.role != "tool" and _message_matches(record, boundary):
                return _cut_after_boundary(list(reversed(following)), boundary)
            following.append((record, offset))
    except OSError:
        return "rollout_unreadable"
    except ValueError:
        return "rollout_tail_invalid"
    if boundary_outside_tail:
        return f"boundary_outside_tail:{boundary.role}"
    if in_step:  # The rollout's first step.
        return _cut_after_step(list(reversed(following)), boundary, unanswered)
    return f"boundary_not_found:{boundary.role}"


def _is_user_item(record: object) -> bool:
    payload = _payload(record)
    item = payload.get("item") if payload is not None else None
    return (
        payload is not None
        and payload.get("type") == "item_completed"
        and isinstance(item, dict)
        and item.get("type") in _ITEM_TYPES["user"]
    )


def codex_rollout_opening_send_cut(stream: BinaryIO) -> int | str:
    """Cut after the message that opened a session with no finished reply yet, or say why not.

    What Codex sent then is everything through that message. A session opened from a memory save starts
    this way, holding the earlier history as injected text that names no CORSIA row. Injected items have
    no ``item_completed`` record, so only a message a turn really sent matches. A message sent after a
    tool call is not the opening one, and a copy ending there could hold a call without its result.
    Codex writes that record directly before the message (0.157.1) or directly after it (0.179.0), so the cut
    is after both.
    The read has no size limit: it goes back only to the newest receipt, and a file with none holds one send.
    Reasons: ``opening_send_not_found``, ``opening_send_answered``, ``rollout_tail_invalid``,
    ``rollout_unreadable``.
    """
    cut: int | None = None
    following: tuple[dict[str, Any], int] | None = None
    item_end: int | None = None  # Set only while reading the record directly before a user item.
    try:
        for record, offset in _reverse_records(stream):
            if _token_count(record):
                return "opening_send_answered"
            written_after, item_end = item_end, None
            if _response_call_id(record) is not None:
                cut = None  # Every message found so far came after this call.
            elif _is_user_item(record):
                cut = _record_end(stream, following[1]) if following and _is_user_message(following[0]) else None
                item_end = _record_end(stream, offset)
            elif written_after is not None and _is_user_message(record):
                cut = written_after
            following = (record, offset)
    except OSError:
        return "rollout_unreadable"
    except ValueError:
        return "rollout_tail_invalid"
    return "opening_send_not_found" if cut is None else cut


def _is_user_message(record: object) -> bool:
    payload = _payload(record)
    return _response_item(record, "message") and payload is not None and payload.get("role") == "user"


def _record_end(stream: BinaryIO, offset: int) -> int:
    stream.seek(offset)
    return offset + len(stream.readline())


def codex_rollout_boundary_prefix_bytes(
    stream: BinaryIO,
    boundary: CodexRolloutBoundary,
) -> int | None:
    """Return a proven bounded-tail prefix; unproven evidence stays cold."""
    cut = codex_rollout_boundary_cut(stream, boundary)
    return cut if isinstance(cut, int) else None
