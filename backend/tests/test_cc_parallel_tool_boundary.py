"""Claude Code writes one transcript line per content block and per tool result.

A parallel batch therefore lands as several assistant lines sharing one
``message.id`` and one user line per ``tool_result``. The warm tool-boundary
cut must hold for that shape whatever order the result lines were written in.
"""

from __future__ import annotations

import json
from io import BytesIO

import pytest

from core import fork_cc_boundary as boundary
from core.fork_cc_boundary_records import tool_prefix_from_stream


def _lines(*records: dict) -> bytes:
    return b"".join(
        json.dumps(record, separators=(",", ":")).encode() + b"\n"
        for record in records
    )


def _assistant_block(message_id: str, block: dict) -> dict:
    return {"type": "assistant", "message": {"id": message_id, "content": [block]}}


def _result_line(tool_id: str) -> dict:
    return {"type": "user", "message": {"content": [{
        "type": "tool_result", "tool_use_id": tool_id, "content": f"result {tool_id}",
    }]}}


def _transcript(calls: tuple[str, ...], written: tuple[str, ...]) -> tuple[bytes, bytes]:
    previous = [
        _assistant_block("msg-previous", {"type": "text", "text": "running"}),
        *(
            _assistant_block("msg-previous", {"type": "tool_use", "id": call, "name": "Bash"})
            for call in calls
        ),
        *(_result_line(call) for call in written),
    ]
    current = _assistant_block(
        "msg-current", {"type": "tool_use", "id": "toolu-current", "name": "mcp__corsia__x"},
    )
    return _lines(*previous), _lines(*previous, current)


def _durable_boundary(calls: tuple[str, ...], last_saved: str):
    return boundary.ClaudeTranscriptBoundary(
        role="tool",
        content=f"result {last_saved}",
        tool_call_id=last_saved,
        message_id=f"row-{last_saved}",
        assistant_step_id="step-previous",
        tool_call_ids=calls,
    )


def test_single_call_boundary_cuts_before_the_current_step() -> None:
    prefix, transcript = _transcript(("toolu-a",), ("toolu-a",))

    assert tool_prefix_from_stream(
        BytesIO(transcript), "toolu-current", _durable_boundary(("toolu-a",), "toolu-a"),
    ) == len(prefix)


@pytest.mark.parametrize("last_saved", ("toolu-a", "toolu-b", "toolu-c"))
@pytest.mark.parametrize(
    "written",
    (
        ("toolu-a", "toolu-b", "toolu-c"),
        ("toolu-c", "toolu-a", "toolu-b"),
    ),
)
def test_parallel_batch_boundary_cuts_whatever_the_result_line_order(
    written: tuple[str, ...], last_saved: str,
) -> None:
    calls = ("toolu-a", "toolu-b", "toolu-c")
    prefix, transcript = _transcript(calls, written)

    assert tool_prefix_from_stream(
        BytesIO(transcript), "toolu-current", _durable_boundary(calls, last_saved),
    ) == len(prefix)


def test_parallel_batch_missing_a_result_is_not_a_boundary() -> None:
    calls = ("toolu-a", "toolu-b", "toolu-c")
    _prefix, transcript = _transcript(calls, ("toolu-c", "toolu-a"))

    assert tool_prefix_from_stream(
        BytesIO(transcript), "toolu-current", _durable_boundary(calls, "toolu-a"),
    ) == "group_unproved:tool"


def test_parallel_batch_followed_by_other_input_is_not_its_boundary() -> None:
    """A later user line belongs after the durable row, so the cut must refuse."""
    calls = ("toolu-a", "toolu-b")
    prefix, _transcript_bytes = _transcript(calls, ("toolu-b", "toolu-a"))
    steer = {"type": "user", "uuid": "steer", "message": {"content": "also check logs"}}
    current = _assistant_block(
        "msg-current", {"type": "tool_use", "id": "toolu-current", "name": "mcp__corsia__x"},
    )

    assert tool_prefix_from_stream(
        BytesIO(prefix + _lines(steer, current)),
        "toolu-current",
        _durable_boundary(calls, "toolu-b"),
    ) == "not_through_boundary:tool"


def test_calls_saved_line_by_line_are_one_step_in_the_agent_s_last_send(isolated_db) -> None:
    """The rows the live save path writes for one parallel message prove the cut in Claude's own file."""
    import sqlite3

    from core import fork_last_send
    from core.fork_cc_boundary_records import boundary_prefix_cut
    from infra.queries import insert_message
    from subagents.child_thread import persist_assistant_step, persist_tool_result

    calls = ("toolu-a", "toolu-b", "toolu-c")
    db = sqlite3.connect(str(isolated_db))
    db.row_factory = sqlite3.Row
    try:
        db.execute("INSERT INTO threads (id,user_id,model,created_at,updated_at) "
                   "VALUES ('cc-live','steve','claude-code/test','t0','t0')")
        db.execute("INSERT INTO active_turns (id,thread_id,execution_epoch,model,status,started_at,boot_epoch) "
                   "VALUES ('turn-1','cc-live',0,'claude-code/test','running','t0','boot')")
        insert_message("cc-live", "user", "look", {"turn_id": "turn-1"}, db=db)
        steps = {
            call: persist_assistant_step(
                "cc-live", turn_id="turn-1", content="", db=db, provider_message_id="msg-previous",
                tool_uses=[{"id": call, "name": "Bash", "arguments": {}}],
            )
            for call in calls
        }
        db.commit()
        for call in ("toolu-b", "toolu-a", "toolu-c"):
            persist_tool_result(
                "cc-live", turn_id="turn-1", tool_use_id=call, name="Bash",
                content=f"result {call}", assistant_step_id=steps[call], db=db,
            )
        db.commit()
    finally:
        db.close()
    prefix, transcript = _transcript(calls, ("toolu-c", "toolu-a", "toolu-b"))

    _boundary, durable = fork_last_send._cuts("cc-live")[0]

    assert durable.role == "tool" and set(durable.tool_call_ids) == set(calls)
    assert boundary_prefix_cut(BytesIO(transcript), durable, "live-session") == len(prefix)
