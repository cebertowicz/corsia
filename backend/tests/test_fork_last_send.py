"""A document fork starts as an exact copy of the agent's last send, for each harness, mid-turn or idle.

(a) mid-turn, once a step's tool calls all have results: the copy is that send, the step and its results;
(b) a step with a call still unanswered: the copy ends before that step;
(c) idle: the copy is the last send with its finished answer;
(d) a review fork takes the same copy;
(e) with a copy, the fork never launches its cold request.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, replace
from types import SimpleNamespace

import pytest

from test_checkpoint_external_adapters import _codex_live_turn, _codex_tool_step, _rollout_bytes

THREAD = "owner"
SESSION = "live-session"


def _row(seq, message_id, role, content="", *, calls=(), call_id=None, step=None, provider=None):
    return SimpleNamespace(
        seq=seq, message_id=message_id, role=role, content=content,
        tool_calls=[{"id": call, "type": "function"} for call in calls],
        tool_call_id=call_id, assistant_step_id=step, provider_message_id=provider,
    )


# One turn: the person asks, the agent reads (a tool step), answers, then is asked again and starts a step.
U1 = _row(1, "u1", "user", "Draft the plan.")
A1 = _row(2, "a1", "assistant", "", calls=("toolu-1",), provider="msg-a1")
T1 = _row(3, "t1", "tool", "read ok", call_id="toolu-1", step="a1")
A2 = _row(4, "a2", "assistant", "Drafted.", provider="msg-a2")
U2 = _row(5, "u2", "user", "Now the budget.")
A3 = _row(6, "a3", "assistant", "", calls=("toolu-3",), provider="msg-a3")


@pytest.fixture
def history(monkeypatch, isolated_db):
    """The agent's history rows as the live projection (unfinished turn included) shows them."""
    from history import projection as history_projection

    rows: list = []
    seen = []

    def render(thread_id, *, db, include_unfinished_turn):
        seen.append(include_unfinished_turn)
        return SimpleNamespace(history_epoch=0, messages=list(rows))

    monkeypatch.setattr(history_projection, "render_portable_history", render)
    return SimpleNamespace(rows=rows, seen=seen)


def _cuts(history, *rows):
    from core import fork_last_send

    history.rows[:] = rows
    return [boundary.message_id for boundary, _durable in fork_last_send._cuts(THREAD)]


def test_cuts_follow_the_live_history_and_never_pass_an_unanswered_step(history):
    assert _cuts(history, U1, A1, T1) == ["t1", "u1"]  # (a) the step's last result, never the step itself
    assert _cuts(history, U1, A1, T1, A2, U2, A3) == ["u2", "a2", "t1", "u1"]  # (b) ends before A3
    assert _cuts(history, U1, A1, T1, A2) == ["a2", "t1", "u1"]  # (c) the finished answer
    assert _cuts(history, U1, A1) == ["u1"]
    assert set(history.seen) == {True}


def test_a_step_waiting_on_one_of_two_calls_is_left_out_with_everything_after_it(history):
    from core import fork_last_send

    both = _row(2, "a1", "assistant", "", calls=("toolu-1", "toolu-2"), provider="msg-a1")
    assert _cuts(history, U1, both, T1) == ["u1"]
    second = _row(4, "t2", "tool", "ok", call_id="toolu-2", step="a1")
    assert _cuts(history, U1, both, T1, second) == ["t2", "u1"]
    history.rows[:] = [_row(seq, f"r{seq}", "user", "x") for seq in range(1, 20)]
    assert len(fork_last_send._cuts(THREAD)) == fork_last_send.NEWEST_CUTS


# ---- Claude Code: the agent's own transcript, cut by the shipped boundary matcher ----

def _cc_user(row_id: str, text: str) -> dict:
    """The user record Claude Code writes for CORSIA's frame, which carries the row id as its uuid."""
    from test_checkpoint_external_adapters import _cc_frame_uuid, _cc_written_user

    return _cc_written_user(_cc_frame_uuid(text, row_id), text)


def _cc_assistant(message_id: str, *content: dict) -> dict:
    return {"type": "assistant", "message": {"id": message_id, "role": "assistant", "content": list(content)},
            "uuid": f"claude-{message_id}", "sessionId": SESSION}


def _cc_result(call_id: str) -> dict:
    return {"type": "user", "message": {"role": "user", "content": [
        {"type": "tool_result", "tool_use_id": call_id, "content": "read ok"}]},
        "uuid": f"claude-result-{call_id}", "sessionId": SESSION}


CC = {
    "u1": _rollout_bytes(_cc_user("u1", "Draft the plan.")),
    "a1": _rollout_bytes(_cc_assistant("msg-a1", {"type": "tool_use", "id": "toolu-1", "name": "Read", "input": {}})),
    "t1": _rollout_bytes(_cc_result("toolu-1")),
    "a2": _rollout_bytes(_cc_assistant("msg-a2", {"type": "text", "text": "Drafted."})),
    "u2": _rollout_bytes(_cc_user("u2", "Now the budget.")),
    "a3": _rollout_bytes(_cc_assistant("msg-a3", {"type": "tool_use", "id": "toolu-3", "name": "Read", "input": {}})),
}
BOOKKEEPING = _rollout_bytes({"type": "system", "subtype": "turn_duration", "uuid": "bookkeeping"})


@dataclass(frozen=True)
class _Request:
    fork_id: str
    thread_id: str
    target: object
    instruction: str
    binary: str | None = "claude"
    reasoning_effort: str | None = None
    vendor_account_id: str | None = None
    warm_source: object = None
    cold_source: object = "history"  # a request that can start cold, as every request built so far could


def _target(harness: str):
    from test_checkpoint_provider_adapters import _target as target

    return target(harness)


@pytest.fixture
def cc(monkeypatch, tmp_path, history):
    """The agent's live Claude Code session; the capture records the cut it was handed."""
    from core import fork_cc

    transcript = tmp_path / "session.jsonl"

    async def live(_thread_id):
        return (SESSION, SimpleNamespace(), str(tmp_path), str(transcript))

    async def capture(thread_id, boundary, *, target, binary, prefix_bytes):
        return SimpleNamespace(boundary=boundary, prefix=transcript.read_bytes()[:prefix_bytes])

    monkeypatch.setattr(fork_cc, "_live_identity", live)
    monkeypatch.setattr(fork_cc, "capture_or_refusal", capture)
    return SimpleNamespace(transcript=transcript, history=history)


def _copy(harness: str):
    from core import fork_last_send

    return asyncio.run(fork_last_send.last_send(THREAD, target=_target(harness), binary="claude"))


@pytest.mark.parametrize(("rows", "written", "copied"), [
    # (a) mid-turn, the read's result in: the copy is the whole send, the step and its result included.
    ((U1, A1, T1), ("u1", "a1", "t1"), ("u1", "a1", "t1")),
    # (b) the agent asked again and its new call is unanswered: the copy ends before that step, on
    # the person's message, which proves a user row matches what Claude Code wrote for CORSIA's frame.
    ((U1, A1, T1, A2, U2, A3), ("u1", "a1", "t1", "a2", "u2", "a3"), ("u1", "a1", "t1", "a2", "u2")),
    # (c) idle: the finished answer is in. Claude's own bookkeeping record after it stays in the copy, as
    # in every memory save; Claude Code never sends it to the model.
    ((U1, A1, T1, A2), ("u1", "a1", "t1", "a2", BOOKKEEPING), ("u1", "a1", "t1", "a2", BOOKKEEPING)),
    # A row the transcript doesn't have yet is passed over: the copy ends one send early, still exact.
    ((U1, A1, T1, A2), ("u1", "a1", "t1"), ("u1", "a1", "t1")),
])
def test_a_claude_code_copy_is_the_transcript_through_the_last_send(cc, rows, written, copied):
    cc.history.rows[:] = rows
    cc.transcript.write_bytes(b"".join(CC.get(part, part) if isinstance(part, str) else part for part in written))

    source = _copy("claude-code")

    assert source.prefix == b"".join(CC.get(part, part) if isinstance(part, str) else part for part in copied)
    assert source.boundary.message_id == [part for part in copied if isinstance(part, str)][-1]


def test_a_claude_code_user_row_sent_without_its_row_id_is_passed_over(cc):
    """A frame sent with no row id gets a uuid Claude makes up, so that row can't be proved; the copy
    ends at the row before it."""
    from test_checkpoint_external_adapters import _cc_written_user

    cc.history.rows[:] = [U1, A1, T1, A2, U2]
    cc.transcript.write_bytes(CC["u1"] + CC["a1"] + CC["t1"] + CC["a2"]
                              + _rollout_bytes(_cc_written_user("claude-made-up", "Now the budget.")))

    source = _copy("claude-code")

    assert source.boundary.message_id == "a2"


# ---- Codex: the agent's own rollout, cut by the shipped rollout matcher ----

@pytest.fixture
def codex(monkeypatch, tmp_path, history):
    from core import fork_codex

    rollout = tmp_path / "rollout.jsonl"
    monkeypatch.setattr(fork_codex, "_registered_rollout", lambda _thread: SimpleNamespace(rollout=str(rollout)))

    async def capture(thread_id, boundary, *, target, prefix_bytes):
        return SimpleNamespace(boundary=boundary, prefix=rollout.read_bytes()[:prefix_bytes])

    monkeypatch.setattr(fork_codex, "capture_or_refusal", capture)
    return SimpleNamespace(rollout=rollout, history=history)


CODEX_USER = _row(1, "anchor-row", "user", "hello")
CODEX_ANSWER = _row(2, "row-a", "assistant", "hi there", provider="codex-agent-1")
CODEX_STEP = _row(3, "row-s", "assistant", "", calls=("exec-1",))
CODEX_RESULT = _row(4, "row-t", "tool", "", call_id="exec-1", step="row-s")
CODEX_NEXT = _row(5, "next-row", "user", "hello")
CODEX_OPEN = _row(6, "row-o", "assistant", "", calls=("exec-2",))
# The rollout's last line may still be being written, so the cut never trusts it; Codex writes its turn's
# end after the receipt.
CODEX_END = _rollout_bytes({"type": "event_msg", "payload": {"type": "task_complete"}})


@pytest.mark.parametrize(("rows", "written", "copied"), [
    # (c) idle: through the answer and its receipt.
    ((CODEX_USER, CODEX_ANSWER), "turn+end", "turn"),
    # (a) mid-turn, the call's output in: through the step and its output.
    ((CODEX_USER, CODEX_ANSWER, CODEX_STEP, CODEX_RESULT), "turn+step+end", "turn+step"),
    # (b) a call still unanswered: the copy ends before that step. Codex writes no receipt between a
    # person's message and the reply, so the newest provable row is the step before it.
    ((CODEX_USER, CODEX_ANSWER, CODEX_STEP, CODEX_RESULT, CODEX_NEXT, CODEX_OPEN), "all", "turn+step"),
])
def test_a_codex_copy_is_the_rollout_through_the_last_send(codex, rows, written, copied):
    parts = {
        "turn": _rollout_bytes(*_codex_live_turn("anchor-row")),
        "step": _rollout_bytes(*_codex_tool_step("exec-1", "call-1")),
        "next": _rollout_bytes(*_codex_live_turn("next-row")[:2], *_codex_tool_step("exec-2", "call-2")[:3]),
        "end": CODEX_END,
    }
    shapes = {"turn": ("turn",), "turn+step": ("turn", "step"), "turn+end": ("turn", "end"),
              "turn+step+end": ("turn", "step", "end"), "all": ("turn", "step", "next")}
    codex.history.rows[:] = rows
    codex.rollout.write_bytes(b"".join(parts[part] for part in shapes[written]))

    source = _copy("codex")

    assert source.prefix == b"".join(parts[part] for part in shapes[copied])


def _said(role: str, text: str) -> dict:
    kind = "input_text" if role == "user" else "output_text"
    return {"type": "response_item", "payload": {
        "type": "message", "role": role, "content": [{"type": kind, "text": text}]}}


# A memory save moves the agent to a new Codex session: its earlier history goes in as plain text that names
# no CORSIA row, and the message that carries the turn on has no row id either.
CODEX_INJECTED = _rollout_bytes(
    {"type": "session_meta", "payload": {"id": "after-the-save"}},
    _said("user", "The saved memory."), _said("assistant", "hi there"), _said("user", "read ok"),
    {"type": "event_msg", "payload": {"type": "task_started", "turn_id": "carried-on"}},
)
_ITEM, _MESSAGE = (_rollout_bytes(record) for record in _codex_live_turn(None)[:2])
# codex-cli 0.157.1 wrote the user's item and then its message; 0.179.0 writes the message first.
CODEX_OPENINGS = {"item_first": (_ITEM, _MESSAGE), "message_first": (_MESSAGE, _ITEM)}
CODEX_SAVED = CODEX_INJECTED + _ITEM + _MESSAGE
CODEX_ROWS = (CODEX_USER, CODEX_ANSWER, CODEX_STEP, CODEX_RESULT)


@pytest.mark.parametrize("order", CODEX_OPENINGS)
@pytest.mark.parametrize("reply_so_far", [
    b"",
    _rollout_bytes(*_codex_tool_step("exec-2", "call-2")[:3]),
    _rollout_bytes(_codex_live_turn(None)[2]) + b'{"type":"response_item","pay',
], ids=["nothing", "a_call", "a_half_written_answer"])
def test_a_codex_copy_right_after_a_memory_save_is_the_send_that_opened_the_new_session(codex, reply_so_far, order):
    opened = CODEX_INJECTED + b"".join(CODEX_OPENINGS[order])
    codex.history.rows[:] = CODEX_ROWS
    codex.rollout.write_bytes(opened + reply_so_far)

    source = _copy("codex")

    assert not isinstance(source, str), source
    assert source.prefix == opened


@pytest.mark.parametrize("order", CODEX_OPENINGS)
@pytest.mark.parametrize("between", [b"", _rollout_bytes(*_codex_tool_step("exec-2", "call-2")[:3])],
                         ids=["at_once", "after_an_open_call"])
def test_a_later_message_never_moves_the_copy_past_the_opening_send(codex, between, order):
    """A copy through a message sent after an open call would hold that call without its result."""
    said = b"".join(CODEX_OPENINGS[order])
    codex.history.rows[:] = CODEX_ROWS
    codex.rollout.write_bytes(CODEX_INJECTED + said + between + said)

    source = _copy("codex")

    assert not isinstance(source, str), source
    assert source.prefix == CODEX_INJECTED + said


def test_an_answered_opening_send_is_not_copied(codex):
    """Its reply is complete, so it is no longer the last send: the copy waits for the answer's own row."""
    answer = _rollout_bytes(*_codex_live_turn(None)[2:]).replace(b"codex-agent-1", b"codex-agent-2")
    codex.history.rows[:] = CODEX_ROWS
    codex.rollout.write_bytes(CODEX_SAVED + answer + CODEX_END)

    assert _copy("codex") == "boundary_not_found:user,opening_send_answered"


@pytest.mark.parametrize("order", CODEX_OPENINGS)
def test_a_codex_opening_message_half_written_gives_no_copy(codex, order):
    """Until both of its records are there, the file isn't known to hold the whole send."""
    codex.history.rows[:] = CODEX_ROWS
    codex.rollout.write_bytes(CODEX_INJECTED + CODEX_OPENINGS[order][0])

    assert _copy("codex") == "boundary_not_found:user,opening_send_not_found"


# Codex marks each call of a step done as it finishes, and writes their outputs once every call is done.
CODEX_CALL_DONE = _rollout_bytes(
    *_codex_tool_step("exec-2", "call-2")[:3],
    {"type": "event_msg", "payload": {"type": "item_completed", "item": {"type": "DynamicToolCall", "id": "exec-2"}}},
)


@pytest.mark.parametrize("before", ["earlier_steps", "a_memory_save"])
def test_a_codex_call_done_before_its_output_is_written_is_passed_over(codex, before):
    """The output wasn't sent yet, so the copy ends at the send before it instead of being refused."""
    earlier = CODEX_SAVED if before == "a_memory_save" else _rollout_bytes(
        *_codex_live_turn("anchor-row"), *_codex_tool_step("exec-1", "call-1"))
    done = _row(6, "row-d", "tool", "", call_id="exec-2", step="row-o")
    codex.history.rows[:] = [*CODEX_ROWS, _row(5, "row-o", "assistant", "", calls=("exec-2",)), done]
    codex.rollout.write_bytes(earlier + CODEX_CALL_DONE)

    source = _copy("codex")

    assert not isinstance(source, str), source
    assert source.prefix == earlier


def _codex_step(*order: str) -> bytes:
    """Records of one step with calls 2 and 3: ``call``, ``done`` and ``out`` by number, and ``receipt``."""
    records = {"receipt": _codex_tool_step("", "")[-1]}
    for number in ("2", "3"):
        step = _codex_tool_step(f"exec-{number}", f"call-{number}")
        records |= {f"call-{number}": step[2], f"done-{number}": step[4], f"out-{number}": step[5]}
    return _rollout_bytes(*(records[name] for name in order))


CODEX_EARLIER = _rollout_bytes(*_codex_live_turn("anchor-row"), *_codex_tool_step("exec-1", "call-1"))
CODEX_PARALLEL_ROWS = (*CODEX_ROWS, _row(5, "row-o", "assistant", "", calls=("exec-2", "exec-3")),
                       _row(6, "row-2", "tool", "", call_id="exec-2", step="row-o"),
                       _row(7, "row-3", "tool", "", call_id="exec-3", step="row-o"))


@pytest.mark.parametrize("earlier", [CODEX_EARLIER, CODEX_SAVED], ids=["earlier_steps", "a_memory_save"])
@pytest.mark.parametrize("order", [
    ("call-2", "call-3", "done-2", "done-3", "out-2", "out-3"),
    ("call-2", "call-3", "done-3", "done-2", "out-2", "out-3"),
    ("call-2", "done-2", "call-3", "done-3", "out-2", "out-3"),
    ("call-2", "call-3", "done-2", "done-3", "out-3", "out-2"),
], ids=["in_turn", "second_done_first", "done_while_calling", "outputs_swapped"])
def test_a_finished_codex_parallel_step_is_in_the_copy(codex, order, earlier):
    step = _codex_step(*order, "receipt")
    codex.history.rows[:] = CODEX_PARALLEL_ROWS
    codex.rollout.write_bytes(earlier + step + CODEX_END)

    source = _copy("codex")

    assert not isinstance(source, str), source
    assert source.prefix == earlier + step


@pytest.mark.parametrize("order", [
    ("call-2", "call-3", "done-2", "done-3"),
    ("call-2", "call-3", "done-2", "done-3", "out-2"),
    ("call-2", "call-3", "done-2", "done-3", "out-3"),
    ("call-2", "call-3", "done-2", "done-3", "out-2", "out-3"),
    ("call-2", "call-3", "done-2", "done-3", "out-3", "receipt"),
], ids=["no_output", "first_output", "second_output", "no_receipt", "an_output_missing_at_the_receipt"])
def test_an_unfinished_codex_parallel_step_is_left_out_whole(codex, order):
    codex.history.rows[:] = CODEX_PARALLEL_ROWS
    codex.rollout.write_bytes(CODEX_EARLIER + _codex_step(*order) + CODEX_END)

    source = _copy("codex")

    assert not isinstance(source, str), source
    assert source.prefix == CODEX_EARLIER


def test_a_codex_output_written_before_its_call_is_marked_done_is_in_the_copy(codex, monkeypatch):
    """The read back stops at the step's start, so history beyond the tail doesn't refuse it."""
    from llm import codex_rollout_boundary

    step = _codex_step("call-2", "out-2", "done-2", "receipt")
    monkeypatch.setattr(codex_rollout_boundary, "_ROLLOUT_TAIL_SCAN_BYTES", len(step + CODEX_END) + 400)
    codex.history.rows[:] = [*CODEX_ROWS, _row(5, "row-o", "assistant", "", calls=("exec-2",)),
                             _row(6, "row-2", "tool", "", call_id="exec-2", step="row-o")]
    codex.rollout.write_bytes(CODEX_EARLIER + step + CODEX_END)

    source = _copy("codex")

    assert not isinstance(source, str), source
    assert source.prefix == CODEX_EARLIER + step


def test_a_codex_step_without_its_receipt_never_takes_the_next_step_s(codex):
    """The next step's receipt proves that step, not the one the row is in."""
    answered = _rollout_bytes(*_codex_live_turn("anchor-row"))
    codex.history.rows[:] = CODEX_ROWS
    codex.rollout.write_bytes(answered + _rollout_bytes(*_codex_tool_step("exec-1", "call-1")[:-1])
                              + _codex_step("call-2", "done-2", "out-2", "receipt") + CODEX_END)

    source = _copy("codex")

    assert not isinstance(source, str), source
    assert source.prefix == answered


def test_a_codex_opening_send_is_copied_however_much_history_the_save_carried(codex, monkeypatch):
    from llm import codex_rollout_boundary

    monkeypatch.setattr(codex_rollout_boundary, "_ROLLOUT_TAIL_SCAN_BYTES", len(CODEX_SAVED) // 2)
    codex.history.rows[:] = CODEX_ROWS
    codex.rollout.write_bytes(CODEX_SAVED)

    source = _copy("codex")

    assert not isinstance(source, str), source
    assert source.prefix == CODEX_SAVED


def test_a_row_a_large_codex_file_does_not_have_yet_is_passed_over(codex, monkeypatch):
    """In a file longer than the read back, a missing newest row looks the same as one further back."""
    from llm import codex_rollout_boundary

    step = _codex_step("call-2", "done-2", "out-2", "receipt")
    monkeypatch.setattr(codex_rollout_boundary, "_ROLLOUT_TAIL_SCAN_BYTES", len(step + CODEX_END) + 400)
    codex.history.rows[:] = [*CODEX_ROWS, _row(5, "row-o", "assistant", "", calls=("exec-2",)),
                             _row(6, "row-2", "tool", "", call_id="exec-2", step="row-o"),
                             _row(7, "next-row", "user", "hello")]
    codex.rollout.write_bytes(CODEX_EARLIER + step + CODEX_END)

    source = _copy("codex")

    assert not isinstance(source, str), source
    assert source.prefix == CODEX_EARLIER + step


def test_rows_further_back_than_the_read_give_no_copy_and_stay_unread(codex, monkeypatch):
    from llm import codex_rollout_boundary

    reads = []
    reverse = codex_rollout_boundary._reverse_records

    def counted(stream, tail_bytes=None):
        reads.append(tail_bytes)
        return reverse(stream, tail_bytes)

    monkeypatch.setattr(codex_rollout_boundary, "_ROLLOUT_TAIL_SCAN_BYTES", len(CODEX_END))
    monkeypatch.setattr(codex_rollout_boundary, "_reverse_records", counted)
    codex.history.rows[:] = CODEX_ROWS
    codex.rollout.write_bytes(CODEX_EARLIER + CODEX_END)

    assert _copy("codex") == "boundary_outside_tail:user,opening_send_answered"
    *rows, opening = reads
    assert rows == [len(CODEX_END)] * 3  # The step's result, the answer and the message: only the tail each time.
    assert opening is None  # Stops at the newest receipt.


# ---- Native: the loop holds what it sent ----

def _response(*, tools: bool, content: str):
    tool_calls = [SimpleNamespace(id="tool-1", name="read", arguments={})] if tools else []
    return SimpleNamespace(content=content, tool_calls=tool_calls, has_tool_calls=tools, finish_reason="stop",
                           usage={"prompt_tokens": 10}, ttft_ms=1)


def _cancel_event(turn_id: str):
    from core.native_turn_control import TurnCancelEvent
    from core.turn_core import TurnIdentity

    cancel = TurnCancelEvent()
    cancel.bind_turn_identity(TurnIdentity(turn_id, 7))
    return cancel


async def _native_loop(monkeypatch, thread: str, cancel, responses, execute_tools, *, on_send=None, refit=None):
    """Run the Native loop for ``thread`` with its provider answering ``responses`` and its tool phase stood in
    for; ``on_send`` sees each send and ``refit`` runs where the next send is refitted."""
    from test_checkpoint_native_resume import _ledger

    from core import turn_iteration, turn_iteration_context, turn_provider_call, turns_steps
    from core.turn_context import NativePreparedContext

    answers = iter(responses)

    async def call_provider(*args, **_kwargs):
        if on_send is not None:
            on_send(args[1])
        return next(answers), False

    async def no_db(*_args, **_kwargs):
        return None

    def refitted(*_args, **_kwargs):
        if refit is not None:
            refit()
        return _ledger()

    monkeypatch.setattr(turn_provider_call, "call_llm", call_provider)
    monkeypatch.setattr(turns_steps, "execute_tool_calls", execute_tools)
    monkeypatch.setattr(turns_steps, "emit_reasoning", no_db)
    monkeypatch.setattr(turns_steps, "lookup_thread_project_id", lambda _sid: no_db())
    monkeypatch.setattr(turn_iteration_context, "refit_provider_payload", refitted)
    monkeypatch.setattr(turn_iteration_context, "maintain_native_checkpoint", no_db)
    monkeypatch.setattr(turn_iteration, "run_in_db", no_db)

    async def on_step(_kind, _payload):
        return None

    agent = SimpleNamespace(model="native/test", max_iterations=4, _connect_mcp=no_db, _strip_think=lambda v: v)
    prepared = NativePreparedContext(messages=({"role": "user", "content": "Draft the plan."},), context_usage={},
                                     tool_definitions=(), context_identity=None, fit_ledger=_ledger())
    await turn_iteration.run_native_iteration(
        agent, "Draft the plan.", thread, "web", thread, on_step, cancel, model="test", turn_provider={},
        model_context_window=100_000, prepared_context=prepared)


STEP = {"role": "assistant", "content": "reading", "tool_calls": [{"id": "tool-1"}]}
RESULT = {"role": "tool", "tool_call_id": "tool-1", "content": "read ok"}


@pytest.mark.asyncio
async def test_a_native_copy_is_what_the_loop_last_sent(monkeypatch):
    from core import fork_last_send, native_last_send
    from infra import state

    thread = "thread-native-copy"
    cancel = _cancel_event("turn-native")
    monkeypatch.setitem(state._active_turns, thread, cancel)  # the turn is bound to its thread
    sent: list[list[dict]] = []
    held_during_tool: list = []
    held_after_results: list = []
    held_at_send: list = []
    step, result = STEP, RESULT

    def on_send(messages):
        held_at_send.append(native_last_send.last_send(thread).messages)
        sent.append([dict(message) for message in messages])

    async def execute_tools(_agent, _response, messages, *_args, **_kwargs):
        # (b) while the call runs, the copy is the send before the step.
        held_during_tool.append(native_last_send.last_send(thread).messages)
        return [*messages, step, result]

    def refit():
        # Between the step's results and the next send (the next send's refit runs here).
        held_after_results.append(native_last_send.last_send(thread).messages)

    await _native_loop(monkeypatch, thread, cancel,
                       (_response(tools=True, content="reading"), _response(tools=False, content="Drafted.")),
                       execute_tools, on_send=on_send, refit=refit)

    first, second = sent
    assert held_at_send == [first, second]
    assert held_during_tool == [first]  # (b)
    # (a) once every result of the step is in, a fork before the next send copies the step and its results.
    assert held_after_results == [[*first, step, result]]
    assert second == [*first, step, result]  # (a): the send after the results is the held copy
    # (c) idle: the last send and its finished answer.
    assert native_last_send.last_send(thread).messages == [*second, {"role": "assistant", "content": "Drafted."}]

    captured = []
    monkeypatch.setattr("core.fork_native_warm.capture_live_warm_source",
                        lambda thread_id, boundary, **kwargs: captured.append((boundary, kwargs["messages"])) or "src")
    held = native_last_send._LAST_SEND[thread]
    native_last_send._LAST_SEND[thread] = replace(held, provider_input_tokens=10, rendered_input_tokens=10)
    assert await fork_last_send.last_send(thread, target=_target("native"), binary=None) == "src"
    assert captured == [(None, [*second, {"role": "assistant", "content": "Drafted."}])]
    native_last_send._LAST_SEND.pop(thread)
    assert await fork_last_send.last_send(thread, target=_target("native"), binary=None) == "native_nothing_held"


@pytest.mark.asyncio
@pytest.mark.parametrize("bound", ["nothing", "a_later_turn", "the_same_turn_still"])
async def test_a_cancelled_turn_no_longer_bound_never_holds_its_step_again(monkeypatch, bound):
    """A cancelled Native turn finishing its tool step after the thread's next turn went to another harness
    (which dropped the held send) holds nothing: only the turn still bound to the thread may hold, and not
    when it was the one bound as the send was dropped."""
    from core import native_last_send
    from infra import state

    thread = "thread-native-cancelled"
    cancel = _cancel_event("turn-cancelled")
    monkeypatch.setitem(state._active_turns, thread, cancel)
    monkeypatch.setattr(native_last_send, "_RETIRED", {}, raising=False)

    async def execute_tools(_agent, _response, messages, *_args, **_kwargs):
        cancel.set()
        if bound == "nothing":
            state._active_turns.pop(thread)
        elif bound == "a_later_turn":
            state._active_turns[thread] = _cancel_event("turn-later")
        native_last_send.forget_last_send(thread)  # the thread's next turn was dispatched on another harness
        return [*messages, STEP, RESULT]

    await _native_loop(monkeypatch, thread, cancel, (_response(tools=True, content="reading"),), execute_tools)

    assert native_last_send.last_send(thread) is None


def _hold_state(text):
    return SimpleNamespace(last_measured_call_usage=None, last_measured_rendered_input_tokens=None,
                           tool_definitions=[], messages=[{"role": "user", "content": text}])


@pytest.mark.asyncio
async def test_a_turn_still_bound_when_its_send_is_dropped_never_holds_again_and_the_next_native_turn_does(
        monkeypatch):
    """The send is dropped for a dispatch on another harness while the old Native turn is still bound and
    draining: its later holds keep nothing. Once it is unbound, the next Native turn holds as usual and the
    retired entry is gone."""
    from core import native_last_send
    from infra import state

    thread = "thread-native-draining"
    old, new = _cancel_event("turn-old"), _cancel_event("turn-new")
    monkeypatch.setattr(native_last_send, "_LAST_SEND", {})
    monkeypatch.setattr(native_last_send, "_RETIRED", {}, raising=False)
    monkeypatch.setitem(state._active_turns, thread, old)
    native_last_send.hold_last_send(_hold_state("before"), thread, None, [{"role": "user", "content": "before"}],
                                    turn=old)
    assert native_last_send.last_send(thread) is not None

    native_last_send.forget_last_send(thread)  # the non-Native dispatch; ``old`` is still bound
    native_last_send.hold_last_send(_hold_state("stale"), thread, None, [{"role": "user", "content": "stale"}],
                                    turn=old)
    native_last_send.hold_results(_hold_state("stale results"), thread, turn=old)
    assert native_last_send.last_send(thread) is None
    assert native_last_send._RETIRED == {thread: old}

    state._active_turns[thread] = new  # the old turn's loop returned; the thread is back on Native
    sent = [{"role": "user", "content": "new"}]
    native_last_send.hold_last_send(_hold_state("new"), thread, "low", sent, turn=new)
    assert native_last_send.last_send(thread).messages is sent
    native_last_send.hold_results(_hold_state("new results"), thread, turn=new)
    assert native_last_send.last_send(thread).messages == [{"role": "user", "content": "new results"}]
    assert native_last_send._RETIRED == {}


@pytest.mark.asyncio
async def test_a_send_dropped_with_no_turn_bound_retires_nothing(monkeypatch):
    from core import native_last_send
    from infra import state

    thread = "thread-native-idle"
    monkeypatch.setattr(native_last_send, "_RETIRED", {thread: _cancel_event("turn-gone")}, raising=False)
    monkeypatch.delitem(state._active_turns, thread, raising=False)
    native_last_send.forget_last_send(thread)  # an idle thread's next turn runs elsewhere, or it ended
    assert native_last_send._RETIRED == {}


# ---- (d), (e) and what happens when a copy can't be made or can't launch ----

FORK_KINDS = ("side_run", "review")


def _kind(name):
    from core.artifact_review_fork_kind import ARTIFACT_REVIEW_KIND
    from core.comment_side_run_kind import COMMENT_SIDE_RUN_KIND

    return {"side_run": COMMENT_SIDE_RUN_KIND, "review": ARTIFACT_REVIEW_KIND}[name]


def _launch(monkeypatch, kind_name, copies, refusals):
    """Run ``fork_last_send.invoke``: each capture returns the next of ``copies``, each warm launch
    raises the next of ``refusals`` (None launches). Returns the launches, the cold request and modes.

    The request here carries a cold source, so these tests show what ``invoke`` does with one; a side run
    carries none and never starts cold (``tests/test_side_run_not_started.py``)."""
    from core import fork_last_send, fork_runtime

    cold = _Request("fork-1", THREAD, _target("claude-code"), "Answer the comments on Design.")
    copies, refusals = list(copies), list(refusals)
    launched, modes = [], []

    async def last_send(thread_id, *, target, binary):
        return copies.pop(0)

    async def invoke(request, _cancel, *, kind):
        launched.append(request)
        if request.warm_source is not None and refusals and (refusal := refusals.pop(0)) is not None:
            raise refusal
        return "done"

    monkeypatch.setattr(fork_last_send, "last_send", last_send)
    monkeypatch.setattr(fork_runtime, "invoke_fork", invoke)
    result = asyncio.run(fork_last_send.invoke(
        cold, asyncio.Event(), _kind(kind_name),
        started=lambda mode, case="": modes.append(mode)))
    return result, launched, cold, modes


@pytest.mark.parametrize("kind_name", FORK_KINDS)
def test_with_a_copy_the_fork_launches_it_and_never_its_cold_request(monkeypatch, kind_name):
    """(d) and (e): both kinds launch the cold request with the copy added and nothing else changed."""
    copy = SimpleNamespace(name="copy")
    result, launched, cold, modes = _launch(monkeypatch, kind_name, [copy], [None])

    assert result == "done" and modes == ["warm"]
    (request,) = launched
    assert request is not cold and request.warm_source is copy
    assert replace(request, warm_source=None) == cold


@pytest.mark.parametrize("launch", ["warm", "cold", "cold_after_warm"])
def test_every_launch_awaits_the_started_callback_before_the_fork_runs(monkeypatch, launch):
    """A started callback that returns an awaitable is awaited before the fork launches, however it launches,
    so its write is committed before the launch."""
    from core import fork_last_send, fork_runtime
    from core.fork_types import WarmForkUnusable

    cold = _Request("fork-1", THREAD, _target("claude-code"), "Answer the comments on Design.")
    order = []

    async def last_send(thread_id, *, target, binary):
        return "nothing_sent" if launch == "cold" else SimpleNamespace(name="copy")

    async def invoke(request, _cancel, *, kind):
        order.append("fork")
        if launch == "cold_after_warm" and request is not cold:
            raise WarmForkUnusable(fork_last_send.ANOTHER_ACCOUNT, reason=fork_last_send.ANOTHER_ACCOUNT)
        return "done"

    def started(mode, case=""):
        async def note():
            order.append(mode)
        return note()

    monkeypatch.setattr(fork_last_send, "last_send", last_send)
    monkeypatch.setattr(fork_runtime, "invoke_fork", invoke)
    result = asyncio.run(fork_last_send.invoke(cold, asyncio.Event(), _kind("side_run"), started=started))

    assert result == "done"
    # each awaited note completed before its fork launched
    assert order == (["warm", "fork"] if launch == "cold_after_warm" else []) + [launch, "fork"]


@pytest.mark.parametrize("kind_name", FORK_KINDS)
def test_no_exact_copy_keeps_the_cold_start_and_names_the_case(monkeypatch, kind_name, caplog):
    from loguru import logger

    handler = logger.add(caplog.handler, level="WARNING", format="{message}")
    try:
        result, launched, cold, modes = _launch(monkeypatch, kind_name, ["tool_calls_outstanding"], [])
    finally:
        logger.remove(handler)

    assert launched == [cold] and modes == ["cold"]
    assert "starts cold, no exact copy: tool_calls_outstanding" in caplog.text


@pytest.mark.parametrize("kind_name", FORK_KINDS)
def test_a_copy_that_changed_before_launch_is_taken_again_once_then_starts_cold(monkeypatch, kind_name):
    from core.fork_types import WARM_PREFIX_CHANGED, WarmForkUnusable

    changed = WarmForkUnusable("prefix changed", reason=WARM_PREFIX_CHANGED)
    first, second = SimpleNamespace(name="first"), SimpleNamespace(name="second")
    _result, launched, cold, modes = _launch(monkeypatch, kind_name, [first, second], [changed, changed])

    assert [request.warm_source for request in launched] == [first, second, None]
    assert launched[-1] is cold and modes == ["warm", "warm", "cold_after_warm"]


@pytest.mark.parametrize("kind_name", FORK_KINDS)
def test_a_copy_of_another_account_s_send_starts_cold_from_a_cold_source(monkeypatch, kind_name):
    from core.fork_last_send import ANOTHER_ACCOUNT
    from core.fork_types import WarmForkUnusable

    _result, launched, cold, _modes = _launch(
        monkeypatch, kind_name, [SimpleNamespace()], [WarmForkUnusable(ANOTHER_ACCOUNT, reason=ANOTHER_ACCOUNT)])

    assert launched[-1] is cold and len(launched) == 2


@pytest.mark.parametrize("kind_name", FORK_KINDS)
def test_a_copy_that_does_not_fit_is_refused_and_never_started_cold(monkeypatch, kind_name):
    """A copy too big for the model is refused, not started cold: a review fork fails and goes back to its
    reviewer, as it did before forks started from the last send; a side run doesn't start."""
    from core.fork_types import WarmForkUnusable

    too_big = WarmForkUnusable("Claude fork initial input exceeds selected context window")
    with pytest.raises(WarmForkUnusable) as refused:
        _launch(monkeypatch, kind_name, [SimpleNamespace()], [too_big])
    assert refused.value is too_big


@pytest.mark.parametrize("kind_name", FORK_KINDS)
def test_a_native_copy_that_does_not_fit_is_refused_like_claude_code_s(monkeypatch, kind_name):
    from core import fork_last_send, fork_native, fork_runtime, native_last_send
    from core.fork_types import WarmForkUnusable

    cold = _Request("fork-1", THREAD, _target("native"), "Answer.", binary=None)
    launched = []

    async def last_send(thread_id, *, target, binary):
        return SimpleNamespace(name="copy")

    async def fits(_request, *, kind):
        return False

    async def invoke(request, _cancel, *, kind):
        launched.append(request)
        return "done"

    monkeypatch.setattr(fork_last_send, "last_send", last_send)
    monkeypatch.setattr(fork_native, "warm_input_fits", fits)
    monkeypatch.setattr(fork_runtime, "invoke_fork", invoke)
    monkeypatch.setattr(native_last_send, "_LAST_SEND", {})
    with pytest.raises(WarmForkUnusable):
        asyncio.run(fork_last_send.invoke(cold, asyncio.Event(), _kind(kind_name)))
    assert launched == []


def test_a_codex_receipt_that_is_still_the_rollout_s_last_line_gives_no_copy(codex):
    """Until Codex writes past it, the receipt line can't be trusted: no row is proved, and the fork keeps
    today's cold start with the case named."""
    codex.history.rows[:] = [CODEX_USER, CODEX_ANSWER]
    codex.rollout.write_bytes(_rollout_bytes(*_codex_live_turn("anchor-row")))

    assert _copy("codex") == "receipt_missing:user,opening_send_answered"


# ---- A switch to another harness and back, or an idle memory save: no copy of the old session's send ----

def _switch_away(source_harness: str, how: str) -> None:
    """Commit-side effect of switching the agent from ``source_harness`` to a Native model, or of installing
    an idle memory save written from that harness's session."""
    from infra.checkpoint_receipts import _retire_source_continuation
    from infra.database import get_db, write_transaction
    from thread import model_runtime

    if how == "switch":
        asyncio.run(model_runtime.post_model_switch_effects(
            THREAD, new_model="openai/test-checkpoint", user_id=None, source_harness=source_harness,
            source_runtime_owner=None, destination_target=SimpleNamespace(harness="native"),
        ))
        return
    record = SimpleNamespace(thread_id=THREAD, source_harness=source_harness, trigger="idle", source_model="m")
    db = get_db()
    try:
        with write_transaction(db, scope="test_idle_install") as connection:
            _retire_source_continuation(record, "m", connection)
    finally:
        db.close()


def _seed_owner() -> None:
    from doc_feedback_helpers import seed_thread
    from infra.database import get_db

    db = get_db()
    try:
        seed_thread(db, THREAD)
        db.commit()
    finally:
        db.close()


@pytest.mark.parametrize("how", ["switch", "idle_memory_save"])
def test_switching_away_from_claude_code_leaves_no_copy_until_it_sends_again(monkeypatch, tmp_path, history, how):
    """A switch to another harness retires the Claude Code session, so after switching back the fork has
    no session to copy and starts cold, never from the old session's send, which lacks the other harness's
    turns. Installing an idle memory save retires it the same way: the next send starts from the save, so
    until then a fork starts cold."""
    from core import fork_cc
    from registry.cc_session import persist_cc_session
    from subagents.cc_invocation import ClaudeInvocation

    _seed_owner()
    transcript = tmp_path / "session.jsonl"
    transcript.write_bytes(CC["u1"] + CC["a1"] + CC["t1"] + CC["a2"])
    history.rows[:] = [U1, A1, T1, A2]
    persist_cc_session(THREAD, SESSION, invocation=ClaudeInvocation(binary="claude", permission_mode="default"))

    async def not_live(_thread_id):
        return None

    async def capture(thread_id, boundary, *, target, binary, prefix_bytes):
        return SimpleNamespace(boundary=boundary, prefix=transcript.read_bytes()[:prefix_bytes])

    monkeypatch.setattr(fork_cc, "_live_identity", not_live)
    monkeypatch.setattr("connections.account_runtime.thread_claude_dir", lambda *_a, **_k: str(tmp_path))
    monkeypatch.setattr(fork_cc, "_transcript_path", lambda provider_id, _dir: str(transcript))
    monkeypatch.setattr(fork_cc, "capture_or_refusal", capture)
    assert fork_cc._registered_identity(THREAD)[0] == SESSION
    assert _copy("claude-code").boundary.message_id == "a2"

    _switch_away("claude-code", how)

    assert fork_cc._registered_identity(THREAD) is None
    assert _copy("claude-code") == "no_session"


@pytest.mark.parametrize("how", ["switch", "idle_memory_save"])
def test_switching_away_from_codex_leaves_no_copy_until_it_sends_again(monkeypatch, tmp_path, history, how):
    """The same for Codex: the switch, or an idle memory save's install, retires the registered rollout."""
    from core import fork_codex
    from core.fork_codex_root import registered_rollout
    from registry import models

    _seed_owner()
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    rollout = sessions / "rollout.jsonl"
    rollout.write_bytes(_rollout_bytes(*_codex_live_turn("anchor-row")) + CODEX_END)
    history.rows[:] = [CODEX_USER, CODEX_ANSWER]
    models.register_artifact(integration="codex", type="thread", external_id="codex-thread", parent_thread_id=THREAD,
                             metadata={"rollout_path": str(rollout)})

    async def capture(thread_id, boundary, *, target, prefix_bytes):
        return SimpleNamespace(boundary=boundary, prefix=rollout.read_bytes()[:prefix_bytes])

    monkeypatch.setattr("llm.codex_rollout_files.default_codex_sessions_root", lambda: sessions)
    monkeypatch.setattr(fork_codex, "capture_or_refusal", capture)
    assert registered_rollout(THREAD).rollout == rollout
    assert _copy("codex").boundary.message_id == "row-a"

    _switch_away("codex", how)

    assert registered_rollout(THREAD) is None
    assert _copy("codex") == "rollout_unregistered"


# ---- Native's held send goes when it stops being the agent's last send ----

def _hold(monkeypatch):
    from core import native_last_send

    monkeypatch.setattr(native_last_send, "_LAST_SEND", {THREAD: native_last_send.LastSend([], [], None, 1, 1)})
    return native_last_send


@pytest.mark.parametrize(("provider", "kept"), [("cc", False), ("codex", False), ("native", True)])
def test_a_turn_on_another_harness_drops_the_held_native_send(monkeypatch, provider, kept):
    from infra import send_dispatch, thread_execution

    store = _hold(monkeypatch)

    async def dispatch(_provider, _context):
        return "sent"

    async def in_db(*_args, **_kwargs):
        return None

    monkeypatch.setattr(thread_execution, "run_in_db", in_db)
    monkeypatch.setattr(thread_execution, "_dispatch_context", lambda *_a, **_k: None)
    monkeypatch.setattr(send_dispatch, "dispatch", dispatch)
    batch = SimpleNamespace(thread_id=THREAD, turn_id="turn-2")
    prepared = SimpleNamespace(provider=provider, prepared_context=None)

    assert asyncio.run(thread_execution._dispatch_prepared(
        batch, prepared, None, attempt_id="a", user=None, ws=None, after_persist_before_dispatch=None)) == "sent"
    assert (store.last_send(THREAD) is not None) is kept


@pytest.mark.parametrize("end", ["user_archive", "retention_archive", "worker_retired", "deleted", "purged"])
def test_a_thread_that_ends_drops_its_held_native_send(monkeypatch, isolated_db, end):
    from datetime import datetime, timezone

    from core import thread_family, thread_lifecycle, thread_lifecycle_workers
    from doc_feedback_helpers import seed_thread
    from infra.database import get_db, write_transaction

    store = _hold(monkeypatch)
    db = get_db()
    try:
        seed_thread(db, THREAD)
        db.execute("INSERT INTO threads(id,user_id,title,created_at,updated_at) VALUES ('parent','owner-token',"
                   "'parent','2026-09-29T00:00:00+00:00','2026-09-29T00:00:00+00:00')")
        db.execute("UPDATE threads SET spawned_by='parent' WHERE id=?", (THREAD,))
        db.commit()
        now = datetime.now(timezone.utc)
        with write_transaction(db, scope="test_thread_end") as connection:
            if end == "user_archive":
                assert thread_lifecycle.set_user_archive_state(connection, THREAD, archived=True)
            elif end == "retention_archive":
                thread_lifecycle._apply_archive(connection, THREAD, now, "dormancy")
            elif end == "worker_retired":
                assert thread_lifecycle_workers.archive_settled_worker(connection, THREAD)
            elif end == "deleted":
                thread_family.delete_thread_family(connection, [THREAD])
            else:  # retention purges only an archived thread
                thread_lifecycle._apply_archive(connection, THREAD, now, "dormancy")
                thread_lifecycle._apply_purge(connection, THREAD, now)
    finally:
        db.close()

    assert store.last_send(THREAD) is None


# A parallel step: two calls whose results CORSIA saved p-1 then p-2, so its last result row is p-2.
AP = _row(2, "ap", "assistant", "", calls=("toolu-p1", "toolu-p2"), provider="msg-ap")
TP1 = _row(3, "tp1", "tool", "read ok", call_id="toolu-p1", step="ap")
TP2 = _row(4, "tp2", "tool", "read ok", call_id="toolu-p2", step="ap")
CC_PARALLEL = {
    "ap": _rollout_bytes(_cc_assistant(
        "msg-ap",
        {"type": "tool_use", "id": "toolu-p1", "name": "Read", "input": {}},
        {"type": "tool_use", "id": "toolu-p2", "name": "Read", "input": {}},
    )),
    "tp1": _rollout_bytes(_cc_result("toolu-p1")),
    "tp2": _rollout_bytes(_cc_result("toolu-p2")),
}


@pytest.mark.parametrize(("written", "copied", "ends_on"), [
    # Claude writes a parallel step's results in its own order. Every result is in, so the copy is the
    # whole send, whichever order the file holds them in.
    (("u1", "ap", "tp1", "tp2"), ("u1", "ap", "tp1", "tp2"), "tp2"),
    (("u1", "ap", "tp2", "tp1"), ("u1", "ap", "tp2", "tp1"), "tp2"),
    # One result isn't written yet: the file doesn't have the step's send yet, so the step is passed
    # over and the copy ends one send early, still exact. It is never refused.
    (("u1", "ap", "tp2"), ("u1",), "u1"),
])
def test_a_claude_code_parallel_step_is_copied_whatever_order_its_results_are_written(
        cc, written, copied, ends_on):
    parts = {**CC, **CC_PARALLEL}
    cc.history.rows[:] = [U1, AP, TP1, TP2]
    cc.transcript.write_bytes(b"".join(parts[part] for part in written))

    source = _copy("claude-code")

    assert not isinstance(source, str), source
    assert source.prefix == b"".join(parts[part] for part in copied)
    assert source.boundary.message_id == ends_on


# The same step as Claude Code really sends it: one transcript line per call, all naming one Claude message,
# and CORSIA saves each line as its own assistant row holding one call. The history lists each row with its
# own result after it, whatever order they were saved in.
SP1 = _row(2, "sp1", "assistant", "", calls=("toolu-p1",), provider="msg-ap")
SP2 = _row(3, "sp2", "assistant", "", calls=("toolu-p2",), provider="msg-ap")
ST1 = _row(4, "tp1", "tool", "read ok", call_id="toolu-p1", step="sp1")
ST2 = _row(5, "tp2", "tool", "read ok", call_id="toolu-p2", step="sp2")
CC_SPLIT = {
    f"sp{n}": _rollout_bytes(_cc_assistant(
        "msg-ap", {"type": "tool_use", "id": f"toolu-p{n}", "name": "Read", "input": {}}))
    for n in (1, 2)
}


@pytest.mark.parametrize(("written", "copied", "ends_on"), [
    (("u1", "sp1", "sp2", "tp1", "tp2"), ("u1", "sp1", "sp2", "tp1", "tp2"), "tp2"),
    (("u1", "sp1", "sp2", "tp2", "tp1"), ("u1", "sp1", "sp2", "tp2", "tp1"), "tp2"),
    (("u1", "sp1", "sp2", "tp2"), ("u1",), "u1"),
    # A result written before the message's next call: whole once every result is in, passed over until then.
    (("u1", "sp1", "tp1", "sp2", "tp2"), ("u1", "sp1", "tp1", "sp2", "tp2"), "tp2"),
    (("u1", "sp1", "tp1", "sp2"), ("u1",), "u1"),
])
def test_parallel_calls_saved_as_one_row_each_are_copied_as_the_one_message_they_were(
        cc, written, copied, ends_on):
    parts = {**CC, **CC_PARALLEL, **CC_SPLIT}
    cc.history.rows[:] = [U1, SP1, ST1, SP2, ST2]
    cc.transcript.write_bytes(b"".join(parts[part] for part in written))

    source = _copy("claude-code")

    assert not isinstance(source, str), source
    assert source.prefix == b"".join(parts[part] for part in copied)
    assert source.boundary.message_id == ends_on


SAVED_CALL = (
    _row(6, "sp1", "assistant", "", calls=("toolu-p1",), provider="msg-ap"),
    _row(7, "tp1", "tool", "read ok", call_id="toolu-p1", step="sp1"),
)
SAVED_TEXT = (_row(6, "say", "assistant", "Checking both files.", provider="msg-ap"),)
SAVED_THINKING = (_row(6, "think", "assistant", "", provider="msg-ap"),)
CC_SAY = {
    "say": _rollout_bytes(_cc_assistant("msg-ap", {"type": "text", "text": "Checking both files."})),
    "think": _rollout_bytes(_cc_assistant(
        "msg-ap", {"type": "thinking", "thinking": "Two files to read.", "signature": "sig"})),
}


@pytest.mark.parametrize(("saved", "written"), [
    # The next call is written before the saved call's result, or after it.
    (SAVED_CALL, ("sp1", "sp2", "tp1")),
    (SAVED_CALL, ("sp1", "sp2", "tp1", "tp2")),
    (SAVED_CALL, ("sp1", "tp1", "sp2")),
    (SAVED_CALL, ("sp1", "tp1", "sp2", "tp2")),
    # The message goes on with text after the result: its next call can still come.
    (SAVED_CALL, ("sp1", "tp1", "say")),
    # Only the message's text is saved so far, and the file already has its call.
    (SAVED_TEXT, ("say", "sp1")),
    (SAVED_TEXT, ("say", "sp1", "tp1")),
    # Only the message's thinking is saved so far, whether or not the file already has more of it.
    (SAVED_THINKING, ("think",)),
    (SAVED_THINKING, ("think", "say")),
    (SAVED_THINKING, ("think", "sp1")),
])
def test_a_message_that_goes_on_past_its_saved_rows_is_passed_over(cc, saved, written):
    """The history is read before the file, so a running agent's file can already hold the message's next
    line. The rows saved so far aren't the whole message: the copy ends one send early, still exact."""
    parts = {**CC, **CC_PARALLEL, **CC_SPLIT, **CC_SAY}
    cc.history.rows[:] = [U1, A1, T1, _row(5, "u2", "user", "Now the budget."), *saved]
    cc.transcript.write_bytes(b"".join(parts[part] for part in ("u1", "a1", "t1", "u2", *written)))

    source = _copy("claude-code")

    assert not isinstance(source, str), source
    assert source.prefix == CC["u1"] + CC["a1"] + CC["t1"] + CC["u2"]
    assert source.boundary.message_id == "u2"


@pytest.mark.parametrize(("rows", "written"), [
    ((U1, SP1, ST1, SP2, ST2), ("sp1", "sp2", "tp1", "tp2")),
    # The message's next call isn't saved yet either, on whichever side of the result: still refused.
    ((U1, SP1, ST1), ("sp1", "sp2", "tp1", "tp2")),
    ((U1, SP1, ST1), ("sp1", "tp1", "sp2", "tp2")),
])
def test_a_call_named_by_two_messages_still_gives_no_copy(cc, rows, written):
    """That file contradicts itself, so nothing older in it is taken either."""
    parts = {**CC, **CC_PARALLEL, **CC_SPLIT}
    again = _rollout_bytes(_cc_assistant(
        "msg-other", {"type": "tool_use", "id": "toolu-p1", "name": "Read", "input": {}}))
    cc.history.rows[:] = rows
    cc.transcript.write_bytes(parts["u1"] + again + b"".join(parts[part] for part in written))

    assert _copy("claude-code") == "group_unproved:tool"


@pytest.mark.parametrize("order", [("think", "say"), ("say", "think")])
def test_a_finished_answer_saved_as_thinking_and_text_is_copied_whole(cc, order):
    parts = {**CC, **CC_SAY}
    text = {"think": "", "say": "Checking both files."}
    cc.history.rows[:] = [U1, *(
        _row(seq, part, "assistant", text[part], provider="msg-ap") for seq, part in enumerate(order, 2))]
    cc.transcript.write_bytes(b"".join(parts[part] for part in ("u1", *order)))

    source = _copy("claude-code")

    assert not isinstance(source, str), source
    assert source.prefix == parts["u1"] + b"".join(parts[part] for part in order)
    assert source.boundary.message_id == order[-1]


def test_a_message_with_many_calls_offers_one_cut_however_many_rows_hold_them(history):
    from core import fork_last_send

    count = fork_last_send.NEWEST_CUTS + 1
    calls = [_row(2 + n, f"s{n}", "assistant", "", calls=(f"toolu-{n}",), provider="msg-many")
             for n in range(count)]
    results = [_row(2 + count + n, f"r{n}", "tool", "ok", call_id=f"toolu-{n}", step=f"s{n}")
               for n in range(count)]

    listed = [row for pair in zip(calls, results) for row in pair]
    assert _cuts(history, U1, *listed) == [f"r{count - 1}", "u1"]
    assert _cuts(history, U1, *(row for row in listed if row is not results[0])) == ["u1"]  # one unanswered


def test_a_transcript_corsia_rebuilt_names_each_call_s_row_and_is_still_copied(cc):
    """After a switch or a cold resume CORSIA writes the file, giving each row its own message id."""
    rebuilt = CC["u1"] + b"".join(
        _rollout_bytes(_cc_assistant(
            f"msg_corsia_{n}", {"type": "tool_use", "id": f"toolu-p{n}", "name": "Read", "input": {}}))
        + CC_PARALLEL[f"tp{n}"]
        for n in (1, 2)
    )
    cc.history.rows[:] = [U1, SP1, ST1, SP2, ST2]
    cc.transcript.write_bytes(rebuilt)

    source = _copy("claude-code")

    assert not isinstance(source, str), source
    assert source.prefix == rebuilt
