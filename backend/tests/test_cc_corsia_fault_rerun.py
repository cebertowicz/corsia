"""A fault of CORSIA's own ends a Claude Code Turn with exactly one re-run (#1853)."""
import asyncio
import json

import pytest

from core.stop_causes import CorsiaFaultEnd
from core.turn_core import TurnIdentity
from infra.database import get_db
from infra.thread_driver import finish_turn
from infra.thread_input_types import ClaimedBatch
from infra.write_admission import ADMISSION_TIMEOUT
from subagents.cc_runtime_state import _LIVE, _Live
from test_cc_tool_failure_fence import _live_with_result_step
from test_cc_tool_result_echo_binding import _seed_thread, _tool_use
from test_harness_overflow_rerun import _now, _turn

pytestmark = pytest.mark.usefixtures("signed_in_defaults")  # a harness turn needs a signed-in Default: no ambient login


@pytest.fixture(autouse=True)
def driven(monkeypatch):
    """Stop each claimed re-run at its hand-off: these tests own the ending Turn, not the next one."""
    from unittest.mock import AsyncMock

    execute = AsyncMock()
    monkeypatch.setattr("infra.thread_execution.execute_claimed_batch", execute)
    return execute

PREFIX = "corsia-fault-continue:"
CONTENT = ("CORSIA ended your previous turn on an internal error of its own. "
           "Continue the work that turn was doing.")
def _refused() -> str:
    """What the reader hands its exit when write admission refused a pump write (cc_stream._finish_reader)."""
    from infra.write_admission import _synthetic_refusal, sqlite_errorname_tag

    error = _synthetic_refusal("database is locked: write admission for insert_replay_message waited 30s",
                               ADMISSION_TIMEOUT)
    return f"CORSIA CC bridge error: {type(error).__name__}: {error}{sqlite_errorname_tag(error)}"


REFUSED = _refused()


def _continues(db, thread):
    return db.execute(
        "SELECT id,role,content,metadata FROM messages WHERE thread_id=? AND id LIKE ?",
        (thread, PREFIX + "%"),
    ).fetchall()


def _own_inputs(db, thread):
    """Every input CORSIA left to run the thread again, whichever rule queued it."""
    return [row["id"] for row in db.execute(
        "SELECT id FROM messages WHERE thread_id=? AND json_extract(metadata,'$.event_type') "
        "IN ('corsia_fault','system.turn.unanswered_input')", (thread,),
    )]


def _notices(db, thread):
    return [row["id"] for row in db.execute(
        "SELECT id FROM messages WHERE thread_id=? AND json_extract(metadata,'$.type')='cc_error'",
        (thread,),
    )]


def _successors(db, thread, turn):
    return db.execute(
        "SELECT id FROM active_turns WHERE thread_id=? AND id<>? AND status='running'", (thread, turn),
    ).fetchall()


@pytest.mark.asyncio
async def test_late_assistant_step_ends_the_turn_with_one_rerun(isolated_db, monkeypatch, driven):
    """The 00:03-00:05Z case: POST /api/cc/_tool-bridge waits for a Step recorded late, fails, and the Turn re-runs."""
    from starlette.requests import Request

    from api import cc_attach
    from core._tool_result_delivery_support import ToolStepBindingTimeout

    db = get_db()
    identity = _seed_thread(db)
    calls = []
    live = await _live_with_result_step(db, identity, lambda *_: None, calls)
    session = live.session
    live.tool_token = "bridge-token"
    # The Step for "late" is never recorded in time: a stalled loop or a held write lock.
    monkeypatch.setattr(cc_attach, "_SPAWN_LOCK_TIMEOUT_S", 0.05)
    request = Request({
        "type": "http", "method": "POST", "path": "/api/cc/_tool-bridge/thread-1", "headers": [],
        "query_string": b"", "client": ("127.0.0.1", 9000),
    })
    try:
        response = await cc_attach.execute_cc_tool(request, "thread-1", {
            "name": "read_file", "arguments": {"path": "other.txt"},
            "invocation_id": "late", "provider_tool_call_id": "late",
        }, "bridge-token")
        with pytest.raises(ToolStepBindingTimeout):  # what the server answers with a 500
            await anext(response.body_iterator)
        assert session._terminal_driver is not None
        await asyncio.wait_for(asyncio.shield(session._terminal_driver), 2)
        turn = db.execute("SELECT status,error FROM active_turns WHERE id=?", (identity.turn_id,)).fetchone()
        assert (turn["status"], turn["error"]) == (
            "error", "CC tool invocation lacks its exact provider Assistant Step",
        )
        [row] = _continues(db, "thread-1")
        assert (row["id"], row["role"], row["content"]) == (PREFIX + identity.turn_id, "system", CONTENT)
        metadata = json.loads(row["metadata"])
        assert metadata["cause"] == metadata["event_type"] == "corsia_fault"
        assert metadata.get("summary") is None
        assert _notices(db, "thread-1") == []  # the re-run answers; nothing to wake by hand
        assert _successors(db, "thread-1", identity.turn_id), "the thread did not run again"
        driven.assert_awaited_once()
        assert calls == []  # the call whose Step never arrived did nothing
    finally:
        await session.terminate()
        _LIVE.pop("thread-1", None)
        db.close()


@pytest.mark.asyncio
async def test_an_empty_call_id_is_not_a_corsia_fault(isolated_db, monkeypatch):
    """Only the late-Step wait is ours to re-run; a call with no provider id still ends visibly."""
    from api import cc_attach
    from core._tool_result_delivery_support import ToolResultBindingError

    db = get_db()
    identity = _seed_thread(db)
    live = await _live_with_result_step(db, identity, lambda *_: None, [], with_step=False)
    session = live.session
    try:
        with pytest.raises(ToolResultBindingError):
            await cc_attach._execute_admitted_tool(live, "thread-1", {
                "name": "read_file", "arguments": {"path": "file.txt"},
                "invocation_id": "bad", "provider_tool_call_id": "",
            })
        await asyncio.wait_for(asyncio.shield(session._terminal_driver), 2)
        assert not _continues(db, "thread-1")
        assert len(_notices(db, "thread-1")) == 1
    finally:
        await session.terminate()
        _LIVE.pop("thread-1", None)
        db.close()


@pytest.mark.asyncio
async def test_rerun_history_shows_which_calls_finished(isolated_db, monkeypatch, driven):
    """The re-run starts cold from CORSIA's rows: a finished call keeps its result, an open one says so."""
    from api import cc_attach
    from history.projection import render_portable_history
    from subagents.cc_handle_close import finalize
    from subagents.cc_process_exit import handle_process_exit

    monkeypatch.setattr("infra.state.broadcast_to_thread", lambda *_: None)
    db = get_db()
    identity = _seed_thread(db)
    calls = []
    live = await _live_with_result_step(db, identity, lambda *_: None, calls, with_step=False)
    session = live.session
    from unittest.mock import AsyncMock

    session.record_tool_reply = AsyncMock()  # no CLI here to report the call's context size
    step = _tool_use("done", "sent.txt")
    step["tool_uses"].append({"id": "open", "name": "mcp__corsia__read_file", "input": {"path": "open.txt"}})
    try:
        await session._on_event(step)
        db.commit()
        await asyncio.wait_for(cc_attach._execute_admitted_tool(live, "thread-1", {
            "name": "read_file", "arguments": {"path": "sent.txt"},
            "invocation_id": "done", "provider_tool_call_id": "done",
        }), 5)
        # The reader then crashes on a refused write; the process is gone.
        session._reader.cancel()
        await asyncio.gather(session._reader, return_exceptions=True)
        assert await handle_process_exit("thread-1", live, 1, REFUSED, lambda *_: None, finalize_callback=finalize)
        assert [row["id"] for row in _continues(db, "thread-1")] == [PREFIX + identity.turn_id]
        assert calls == [("read_file", {"path": "sent.txt"})]
        replay = render_portable_history("thread-1", db=db)
        results = {
            message.tool_call_id: message
            for turn in replay.turns for message in turn.messages if message.role == "tool"
        }
        assert set(results) == {"done", "open"}
        assert results["done"].content == "canonical completed result"
        assert not results["done"].synthetic_tool_result
        assert results["open"].synthetic_tool_result
        assert results["open"].content.startswith("Claude Code did not provide a result")
        # The open call may have been cancelled partway through its effect: the
        # replay declares it NEVER RECORDED, so the agent verifies before repeating it.
        assert replay.missing_result_stub_seqs == (results["open"].seq,)
        # The re-run's own input is the continue line, after that history.
        [batch] = [call.args[0] for call in driven.await_args_list]
        assert [(item.message_id, item.content) for item in batch.items] == [(PREFIX + identity.turn_id, CONTENT)]
    finally:
        await session.terminate()
        _LIVE.pop("thread-1", None)
        db.close()


async def _exit(db, thread, turn_id, stderr):
    from subagents.cc_process_exit import handle_process_exit

    live = _Live(session=None, parent_thread_id=None, name="cc",
                 corsia_turn=TurnIdentity(turn_id, 1), turn_active=True)
    _LIVE.put(thread, live)
    try:
        # No caller transaction, as from the reader: the exit commits and drives its own successor.
        assert await handle_process_exit(
            thread, live, 1, stderr, lambda *_: None,
            finalize_callback=lambda t, *_args, **_kwargs: _LIVE.pop(t, None),
        )
    finally:
        _LIVE.pop(thread, None)


@pytest.mark.asyncio
async def test_refused_pump_write_reruns_once_and_a_repeat_ends_visibly(isolated_db, driven):
    """The reader crashed on a write-admission refusal: one re-run; the re-run's own fault is told, not re-run."""
    from infra.input_writes import begin_batch_write, settle_batch_write

    db = get_db()
    _turn(db, model="claude-code/sonnet")
    await _exit(db, "thread", "t1", REFUSED)
    assert [row["id"] for row in _continues(db, "thread")] == [PREFIX + "t1"]
    assert _notices(db, "thread") == []
    [rerun] = _successors(db, "thread", "t1")
    batch = driven.await_args.args[0]
    assert batch.turn_id == rerun["id"]
    # The re-run's input reached the CLI before its own reader crashed.
    begin_batch_write(batch, attempt_id="rerun-write", started_at=_now(), db=db)
    settle_batch_write("rerun-write", outcome="accepted", db=db)
    db.commit()

    await _exit(db, "thread", rerun["id"], f"a warning the CLI printed\n{REFUSED}")
    assert [row["id"] for row in _continues(db, "thread")] == [PREFIX + "t1"]  # no chain
    [notice] = _notices(db, "thread")  # the re-run's failure is shown, by its cause and not the CLI's warning
    content = db.execute("SELECT content FROM messages WHERE id=?", (notice,)).fetchone()["content"]
    assert content.startswith("\u26a0\ufe0f Claude Code stopped: CORSIA CC bridge error: OperationalError")
    assert not _successors(db, "thread", rerun["id"])


@pytest.mark.asyncio
async def test_rerun_refused_before_it_runs_writes_the_held_back_notice(isolated_db, driven):
    from test_harness_overflow_rerun import _fail_rerun_write

    db = get_db()
    _turn(db, model="claude-code/sonnet")
    await _exit(db, "thread", "t1", REFUSED)
    assert _notices(db, "thread") == []
    assert PREFIX + "t1" in _fail_rerun_write(db, driven.await_args.args[0])
    [notice] = db.execute(
        "SELECT id,json_extract(metadata,'$.type') AS type,json_extract(metadata,'$.cause') AS cause "
        "FROM messages WHERE thread_id='thread' AND json_extract(metadata,'$.type')='cc_error'",
    ).fetchall()
    assert tuple(notice) == ("corsia-fault-unanswered:t1", "cc_error", "process_exited")


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["refused", "never_saved", "other_fault"])
async def test_a_refused_result_save_reruns_once_with_the_result_kept(isolated_db, monkeypatch, driven, case):
    """The tool ran and write admission refused its result (#3658): one re-run, which sees the result.

    A result the exit could not save either, or any other fault, ends visibly with no re-run:
    the next run could not tell that the call already happened.
    """
    from api import cc_attach
    from core._tool_result_delivery_support import ToolResultBindingError
    from history.projection import render_portable_history
    from infra import completed_tool_results
    from infra.write_admission import _synthetic_refusal
    from subagents import harness_tool_bridge
    from tools.recorded_call import CompletedToolFailure

    monkeypatch.setattr("infra.state.broadcast_to_thread", lambda *_: None)
    db = get_db()
    identity = _seed_thread(db)
    live = await _live_with_result_step(db, identity, lambda *_: None, [])
    session = live.session
    error = _synthetic_refusal(
        "database is locked: write admission for persist_harness_tool_result waited 30s", ADMISSION_TIMEOUT,
    ) if case != "other_fault" else RuntimeError("a fault that is not the lock's")

    async def refuse(*_args, **_kwargs):
        raise error

    def unbindable(*_args, **_kwargs):
        raise ToolResultBindingError("no exact declaration for this result")

    monkeypatch.setattr(harness_tool_bridge, "_persist_delivery_off_loop", refuse)
    if case == "never_saved":
        monkeypatch.setattr(completed_tool_results, "_persist_one_completed_tool_result", unbindable)
    try:
        with pytest.raises(CompletedToolFailure):
            await cc_attach._execute_admitted_tool(live, "thread-1", {
                "name": "read_file", "arguments": {"path": "file.txt"},
                "invocation_id": "invocation", "provider_tool_call_id": "call",
            })
        await asyncio.wait_for(asyncio.shield(session._terminal_driver), 5)
        assert db.execute(
            "SELECT status FROM active_turns WHERE id=?", (identity.turn_id,),
        ).fetchone()["status"] == "error"
        [result] = [message for turn in render_portable_history("thread-1", db=db).turns
                    for message in turn.messages if message.role == "tool"]
        assert result.synthetic_tool_result is (case == "never_saved")
        if case != "refused":
            assert not _continues(db, "thread-1") and len(_notices(db, "thread-1")) == 1
            assert len(_own_inputs(db, "thread-1")) == 1  # the unanswered-message wake, as before
            return
        # A person's message started this Turn: the re-run answers it, so no second wake asks for that.
        assert _own_inputs(db, "thread-1") == [PREFIX + identity.turn_id]
        assert _notices(db, "thread-1") == []
        # What the re-run starts from: the finished call's real result, then the continue line.
        assert result.content == "canonical completed result"
        [batch] = [call.args[0] for call in driven.await_args_list]
        assert [(item.message_id, item.content) for item in batch.items] == [(PREFIX + identity.turn_id, CONTENT)]
    finally:
        await session.terminate()
        _LIVE.pop("thread-1", None)
        db.close()


def test_failed_rerun_has_no_third_run(isolated_db):
    db = get_db()
    _turn(db, model="claude-code/sonnet")
    first = finish_turn("t1", outcome="error", ended_at=_now(), successor_turn_id="t2",
                        boot_epoch="boot", error=CorsiaFaultEnd(REFUSED), db=db)
    assert isinstance(first.successor, ClaimedBatch)
    second = finish_turn(first.successor.turn_id, outcome="error", ended_at=_now(), successor_turn_id="t3",
                         boot_epoch="boot", error=CorsiaFaultEnd(REFUSED), db=db)
    assert not isinstance(second.successor, ClaimedBatch)
    assert [row["id"] for row in _continues(db, "thread")] == [PREFIX + "t1"]


@pytest.mark.asyncio
async def test_stop_is_never_rerun(isolated_db):
    from subagents.cc_process_exit import finish_process_exit

    db = get_db()
    _turn(db, model="claude-code/sonnet")
    live = _Live(session=None, parent_thread_id=None, name="cc",
                 corsia_turn=TurnIdentity("t1", 1), turn_active=True)
    live.checkpoint_wait_scope.request_stop()
    await finish_process_exit("thread", live, 1, REFUSED, lambda *_: None, db)
    assert not _continues(db, "thread")


@pytest.mark.asyncio
@pytest.mark.parametrize("crash", ["", "\nCORSIA CC bridge error: RuntimeError: boom"])
async def test_a_reader_crash_keeps_the_sign_in_cause_the_cli_reported(isolated_db, driven, crash):
    """The crash text now follows the CLI's own line (#3658); the notice and its cause stay the same."""
    db = get_db()
    _turn(db, model="claude-code/sonnet")
    await _exit(db, "thread", "t1", "Not logged in \u00b7 Please run /login" + crash)
    assert not _continues(db, "thread")
    [notice] = db.execute(
        "SELECT content,json_extract(metadata,'$.cause') AS cause,json_extract(metadata,'$.cause_kind') AS kind "
        "FROM messages WHERE thread_id='thread' AND json_extract(metadata,'$.type')='cc_error'",
    ).fetchall()
    assert tuple(notice) == (
        "Claude is signed out of Claude Code. Sign it in again under Settings \u203a Providers.",
        "process_exited", "sign_in_expired",
    )
