"""A side run started while the agent's turn is running cuts the agent's own transcript or rollout at its
last finished turn: the running turn's records, including a line still being written, come after the cut,
and the frozen prefix still passes its digest after the turn appends more."""

from __future__ import annotations

import hashlib
import json
import uuid

import pytest

from history.types import DurableBoundaryMessage
from test_checkpoint_external_adapters import _codex_live_turn, _codex_tool_step, _rollout_bytes

PARTIAL = b'{"type":"assistant","message":{"id":"msg-now","content":[{"type":"te'


def _cc_user(row_uuid: str, text: str) -> dict:
    return {"type": "user", "message": {"role": "user", "content": text}, "uuid": row_uuid,
            "sessionId": "live-session"}


def _cc_assistant(message_id: str, *content: dict) -> dict:
    return {"type": "assistant", "message": {"id": message_id, "role": "assistant", "content": list(content)},
            "uuid": f"row-{message_id}", "sessionId": "live-session"}


def test_a_claude_code_cut_taken_mid_turn_is_the_last_finished_turn_and_its_snapshot_holds(tmp_path):
    from core import fork_cc
    from core.fork_cc_boundary import _boundary_prefix_bytes_from_path

    finished = _rollout_bytes(
        _cc_user("user-1", "Draft the plan."),
        _cc_assistant("msg-last", {"type": "text", "text": "Drafted."}),
        {"type": "system", "subtype": "turn_duration", "uuid": "bookkeeping-1"},
    )
    running = _rollout_bytes(
        _cc_user("user-2", "Now the budget."),
        _cc_assistant("msg-now", {"type": "tool_use", "id": "toolu-now", "name": "Read", "input": {}}),
    )
    boundary = DurableBoundaryMessage(role="assistant", content="Drafted.", message_id="row-last",
                                      provider_message_id="msg-last")
    transcript = tmp_path / "session.jsonl"
    transcript.write_bytes(finished)
    before = _boundary_prefix_bytes_from_path(str(transcript), boundary, "live-session")
    transcript.write_bytes(finished + running + PARTIAL)

    cut = _boundary_prefix_bytes_from_path(str(transcript), boundary, "live-session")

    assert cut == before == len(finished)
    prefix = transcript.read_bytes()[:cut]
    source = fork_cc.CCWarmSource("owner", None, "live-session", str(transcript), cut,
                                  hashlib.sha256(prefix).hexdigest(), None, None)
    with transcript.open("ab") as stream:  # the running turn keeps writing after the capture
        stream.write(b'xt":"working"}]}}\n' + _rollout_bytes(_cc_user("user-3", "And the dates.")))
    _snapshot_id, snapshot = fork_cc._snapshot(source)
    assert snapshot.read_bytes() == finished


def _codex_header(session_id: str) -> dict:
    return {"type": "session_meta", "payload": {"id": session_id, "cwd": "/workspace"}}


CODEX_BOUNDARY = DurableBoundaryMessage(role="assistant", content="hi there", message_id="row-a",
                                        provider_message_id="codex-agent-1")


def _cut(path):
    from llm.codex_rollout_boundary import codex_rollout_boundary_cut

    with path.open("rb") as stream:
        return codex_rollout_boundary_cut(stream, CODEX_BOUNDARY)


def test_a_codex_cut_taken_mid_turn_is_the_last_finished_turn_and_its_prefix_holds(tmp_path):
    from llm.codex_rollout_files import codex_rollout_prefix_proof, read_codex_rollout_prefix

    session_id = str(uuid.uuid4())
    finished = _rollout_bytes(_codex_header(session_id), *_codex_live_turn("anchor-row"))
    started = _rollout_bytes(*_codex_live_turn("next-row")[:2])
    rollout = tmp_path / "rollout.jsonl"
    rollout.write_bytes(finished + started)
    before = _cut(rollout)
    with rollout.open("ab") as stream:  # the running turn's tool call, its last record half written
        stream.write(_rollout_bytes(*_codex_tool_step("tool-now", "call-now")[:3]) + PARTIAL)

    cut = _cut(rollout)

    assert cut == before == len(finished)
    size, digest, header, _restored = codex_rollout_prefix_proof(rollout, cut)
    assert (size, header["id"]) == (len(finished), session_id)
    with rollout.open("ab") as stream:
        stream.write(b'"}\n' + _rollout_bytes(*_codex_tool_step("tool-now", "call-now")[3:]))
    assert codex_rollout_prefix_proof(rollout, cut)[:2] == (size, digest)
    assert hashlib.sha256(read_codex_rollout_prefix(rollout, cut)).hexdigest() == digest


@pytest.mark.parametrize("broken", [
    b'{"type":"event_msg","payload":{"type":"agent_reasoning"}}\r',  # a record ending in a bare carriage return
    b'{"type":"event_msg",\r"payload":{"type":"agent_reasoning"}}\n',  # a record split by one
])
def test_only_the_final_line_may_lack_its_newline(tmp_path, broken):
    """A line inside the tail without its newline is still an invalid record, so the cut goes cold."""
    rollout = tmp_path / "rollout.jsonl"
    rollout.write_bytes(_rollout_bytes(_codex_header(str(uuid.uuid4())), *_codex_live_turn("anchor-row"))
                        + broken + _rollout_bytes(*_codex_live_turn("next-row")[:2]) + PARTIAL)

    assert _cut(rollout) == "rollout_tail_invalid"


def test_a_finished_rollout_whose_boundary_record_lacks_its_newline_is_not_cut_before_it(tmp_path):
    """The final line is skipped even when it is the boundary: no cut is found, so the run starts cold."""
    # The turn's last record is the assistant message the boundary names.
    finished = _rollout_bytes(_codex_header(str(uuid.uuid4())), *_codex_live_turn("anchor-row")[:3])
    rollout = tmp_path / "rollout.jsonl"
    rollout.write_bytes(finished)
    assert _cut(rollout) == "receipt_missing:assistant"  # found, with its newline

    rollout.write_bytes(finished.rstrip(b"\n"))

    assert _cut(rollout) == "boundary_not_found:assistant"


def test_a_codex_running_turn_past_the_bounded_tail_starts_cold(tmp_path):
    """The cut only scans the rollout's last 4 MiB, so a running turn that wrote more than that since the
    last finished turn leaves the boundary outside it: no cut, so the side run starts cold."""
    from llm.codex_rollout_boundary import _ROLLOUT_TAIL_SCAN_BYTES

    assert _ROLLOUT_TAIL_SCAN_BYTES == 4 * 1024 * 1024
    output = {"type": "response_item", "payload": {
        "type": "function_call_output", "call_id": "call-now", "output": "x" * (64 * 1024)}}
    line = json.dumps(output, separators=(",", ":")).encode() + b"\n"
    rollout = tmp_path / "rollout.jsonl"
    rollout.write_bytes(
        _rollout_bytes(_codex_header(str(uuid.uuid4())), *_codex_live_turn("anchor-row"),
                       *_codex_live_turn("next-row")[:2])
        + line * (_ROLLOUT_TAIL_SCAN_BYTES // len(line) + 1)
        + PARTIAL
    )

    assert _cut(rollout) == "boundary_outside_tail:assistant"
