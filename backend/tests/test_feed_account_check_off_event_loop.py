"""The account check before each message to a live Claude process runs on the database pool.

The check opens its own connection and can wait on SQLite, so it may not run on the thread that drives
the event loop. Off the loop, a Stop, a close, a process exit, a cancel or another message can arrive
while it runs: these cases hold the real check, deliver one of them, release the check, and look at
what reached the process.
"""

from __future__ import annotations

import asyncio
import json
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from cc_runtime_fixtures import (  # noqa: F401 - shared process fixtures
    _seed_parent,
    cc_target,
    child_db,
    fake_claude,
    feed_main_with_persisted_input,
)
from connections import fact_memo
from connections.account_policy import AccountAdmissionError
from infra.send_types import StoppedBeforeWrite
from subagents import vendor_write_admission as admission
from subagents.cc_runtime_errors import CCProcessExitedBeforeWrite
from subagents.cc_runtime_state import _LIVE
from test_cc_held_reply_steer import _accept_steer, _live, _row, cc_attach_execute
from test_cc_tool_result_echo_binding import _seed_thread, _tool_use

HANG_GUARD = 30  # ends a broken run; no case asserts on time


class Check:
    """The real check before a message: where each call ran, and a hold on it."""

    def __init__(self, real) -> None:
        self.real = real
        self.threads: list[int] = []
        self.scopes: list[object] = []
        self.finished = 0
        self.held = False
        self.entered, self.release = threading.Event(), threading.Event()

    def __call__(self, session, provider):
        if session._proc is None:  # the launch check, before there is a process to write to
            return self.real(session, provider)
        self.threads.append(threading.get_ident())
        self.scopes.append(fact_memo._scope.answers)
        if self.held:
            self.entered.set()
            assert self.release.wait(HANG_GUARD), "the held check was never released"
        try:
            return self.real(session, provider)
        finally:
            self.finished += 1

    async def running(self) -> None:
        assert await asyncio.to_thread(self.entered.wait, HANG_GUARD), "the check never started"


class Process:
    """A Claude process whose kill is a signal: its return code appears only once it is reaped."""

    def __init__(self) -> None:
        self.frames: list[dict] = []
        self.returncode: int | None = None
        self.stdout = self.stderr = self.pid = None
        self.reaped = asyncio.Event()
        self.stdin = SimpleNamespace(
            write=lambda data: self.frames.append(json.loads(data)), drain=AsyncMock(),
            is_closing=lambda: False, close=lambda: None,
        )

    def kill(self) -> None:
        """The signal is sent; the process has not been reaped yet."""

    async def wait(self) -> int:
        await self.reaped.wait()
        self.returncode = -9
        return self.returncode

    @property
    def texts(self) -> list[str]:
        return [frame["message"]["content"] for frame in self.frames]


@pytest.fixture
def check(monkeypatch):
    held = Check(admission.require_session_write)
    monkeypatch.setattr(admission, "require_session_write", held)
    yield held
    held.release.set()


@pytest.fixture
async def turn(isolated_db, signed_in_defaults, check, monkeypatch):
    """A running Turn on a real session, admitted on the signed-in Default, over a stand-in process."""
    from infra.database import get_db
    from subagents.cc_stream import CCStreamSession

    monkeypatch.setattr("infra.send_broadcast.broadcast_message_rows", AsyncMock())
    db = get_db()
    identity = _seed_thread(db)
    session = CCStreamSession(binary="unused", session_id="fixture", corsia_thread_id="thread-1")
    session.corsia_turn_identity = identity
    session.record_tool_reply = AsyncMock()
    session.tool_context.base, session.tool_context.input_measured = 100, True
    admission.prepare_session_launch(session, "claude-code")
    session._proc = Process()
    live = _live(identity, session)
    try:
        yield SimpleNamespace(db=db, identity=identity, session=session, live=live, process=session._proc)
    finally:
        session._proc.reaped.set()
        _LIVE.reset()
        db.close()


def _feed(turn, **kwargs) -> tuple[asyncio.Task, list[str]]:
    seen: list[str] = []
    return asyncio.create_task(turn.session.feed(
        "hello", input_context=("row", 30), on_write_observed=lambda: seen.append("written"),
        on_accepted=lambda: seen.append("accepted"), **kwargs,
    )), seen


def _assert_nothing_written(turn, seen) -> None:
    assert turn.process.frames == [] and seen == []
    assert turn.session.input_frame_log == [] and turn.session.tool_context.pending_inputs == {}


async def _held_steer(turn, check) -> asyncio.Task:
    """The tool task that holds the last reply, stopped inside its steer's account check."""
    from subagents.cc_runtime_events import _make_on_event

    on_event = _make_on_event(turn.live, "thread-1", lambda *_a: None, turn.db)
    await on_event(_tool_use("provider-1", "a.md"))
    _accept_steer()
    check.held = True
    task = asyncio.create_task(cc_attach_execute(turn.live, "provider-1", "a.md"))
    await check.running()
    return task


async def _until(condition) -> None:
    async with asyncio.timeout(HANG_GUARD):
        while not condition():
            await asyncio.sleep(0)


@pytest.mark.asyncio
async def test_the_check_runs_off_the_loop_and_the_frame_is_written(turn, check):
    account = turn.session.vendor_account_id
    task, seen = _feed(turn)
    await task

    assert len(check.threads) == 1 and check.threads[0] != threading.get_ident()
    assert check.scopes == [None]  # no read-once scope is carried to the pool thread
    assert turn.process.texts == ["hello"] and seen == ["written", "accepted"]
    assert turn.session.tool_context.pending_inputs == {"row": 30}
    # The check writes back what the launch already froze.
    assert account is not None
    assert (turn.session.vendor_account_id, turn.session.vendor_account_bound) == (account, True)


@pytest.mark.asyncio
async def test_a_refused_account_raises_its_own_reason_and_writes_nothing(turn, check):
    from connections.vendor_accounts import get_account, set_account_state

    account = get_account(turn.session.vendor_account_id, db=turn.db)
    set_account_state(account["id"], "signed_out", expected_revision=account["revision"], db=turn.db)
    turn.db.commit()

    task, seen = _feed(turn)
    with pytest.raises(AccountAdmissionError) as refused:
        await task
    assert refused.value.reason == "account_signed_out"
    _assert_nothing_written(turn, seen)


@pytest.mark.asyncio
@pytest.mark.parametrize("reader_error", [None, RuntimeError("bridge refused")])
async def test_a_process_that_exits_during_the_check_is_refused_as_a_dead_one(turn, check, reader_error):
    check.held = True
    task, seen = _feed(turn)
    await check.running()
    turn.process.returncode, turn.session._reader_error = 1, reader_error
    check.release.set()

    with pytest.raises(RuntimeError) as refused:
        await task
    if reader_error is None:
        assert isinstance(refused.value, CCProcessExitedBeforeWrite)
        assert "returncode=1" in str(refused.value)
    else:
        assert str(refused.value) == "bridge refused" and refused.value.__cause__ is reader_error
    _assert_nothing_written(turn, seen)


@pytest.mark.asyncio
@pytest.mark.parametrize("returncode", [None, -9])
async def test_a_session_terminated_during_the_check_writes_nothing(turn, check, returncode):
    """A closing session reports no exit, so its error is not the one whose handler waits for that report."""
    check.held = True
    task, seen = _feed(turn)
    await check.running()
    turn.session._request_terminate()
    turn.process.returncode = returncode
    check.release.set()

    with pytest.raises(RuntimeError, match="terminated before provider write") as refused:
        await task
    assert not isinstance(refused.value, CCProcessExitedBeforeWrite)
    _assert_nothing_written(turn, seen)


@pytest.mark.asyncio
async def test_a_cancelled_feed_ends_after_its_check_and_writes_nothing(turn, check):
    check.held = True
    task, seen = _feed(turn)
    await check.running()
    task.cancel()
    for _ in range(5):
        await asyncio.sleep(0)
    assert not task.done() and check.finished == 0  # the cancel waits for the running check
    check.release.set()

    with pytest.raises(asyncio.CancelledError):
        await task
    assert check.finished == 1
    _assert_nothing_written(turn, seen)


@pytest.mark.asyncio
async def test_stop_during_a_steers_check_returns_the_message_unwritten(turn, check, monkeypatch):
    from subagents import cc_stop

    successor = AsyncMock()
    monkeypatch.setattr("infra.thread_execution.drive_claimed_batch", successor)
    steer = await _held_steer(turn, check)
    stop = asyncio.create_task(cc_stop.stop("thread-1", expected_turn_id=turn.identity.turn_id))
    await _until(lambda: turn.session._closing)
    check.release.set()

    with pytest.raises(asyncio.CancelledError):
        await steer
    assert turn.process.frames == [] and turn.session.input_frame_log == []
    # Settled as a proved no-write: back in the queue, where a possible write would be "ambiguous".
    assert tuple(_row(turn.db))[:2] == (None, "queued")
    turn.process.reaped.set()
    assert await stop is True
    assert turn.process.frames == []
    [driven] = successor.await_args_list  # the unwritten message starts the next Turn
    assert [item.message_id for item in driven.args[0].items] == ["steer"]


async def _held_first_message(turn, check):
    """A Turn's first message, stopped inside its account check."""
    from subagents import cc_accept

    settled: list[str] = []

    async def settle(outcome, _detail) -> None:
        settled.append(outcome)

    async def accept() -> None:
        async with _LIVE.lock("thread-1"):
            await cc_accept._feed_frame(
                "thread-1", turn.live, SimpleNamespace(turn_text="hello"), observation,
                settle_delivery=None, settle_delivery_terminal=settle, identity=turn.identity,
                bcast=lambda *_a: None, media_projection=None,
            )

    observation = cc_accept._DeliveryObservation(None)
    check.held = True
    task = asyncio.create_task(accept())
    await check.running()
    return task, observation, settled


@pytest.mark.asyncio
async def test_stop_during_a_turns_first_check_settles_it_cancelled_and_unwritten(turn, check):
    """Stop does not cancel this feed's task: the look after the check ends it, as an ordinary error."""
    from subagents import cc_stop

    task, observation, settled = await _held_first_message(turn, check)
    stop = asyncio.create_task(cc_stop.stop("thread-1", expected_turn_id=turn.identity.turn_id))
    await _until(lambda: turn.session._closing)
    check.release.set()

    with pytest.raises(StoppedBeforeWrite):
        await task
    assert turn.process.returncode is None, "the killed process was still unreaped when the check ended"
    assert (observation.write_observed, observation.accepted, settled) == (False, False, ["cancelled"])
    turn.process.reaped.set()
    assert await stop is True
    assert turn.process.frames == []


@pytest.mark.asyncio
async def test_a_close_without_a_stop_still_fails_the_turns_first_message(turn, check):
    from subagents.cc_process_exit import _CommittedTerminalFailure

    task, observation, settled = await _held_first_message(turn, check)
    turn.session._request_terminate()
    check.release.set()

    with pytest.raises(_CommittedTerminalFailure) as failed:
        await task
    error = failed.value.publication_error  # what the feed raises to its caller
    assert type(error) is RuntimeError and "terminated before provider write" in str(error)
    assert (observation.write_observed, settled, turn.process.frames) == (False, ["error"], [])


@pytest.mark.asyncio
async def test_stop_during_a_main_chats_first_check_sends_no_error_to_the_socket(
    main_db, fake_claude, check, monkeypatch,  # noqa: F811
):
    """The socket's own send and Stop handlers, over a real process."""
    import ws as ws_mod

    monkeypatch.setattr("subagents.cc_runtime_resume._resolve_binary", lambda *_args: fake_claude)
    monkeypatch.setattr("infra.send_effects._schedule_title_effect", lambda *_args: None)
    socket, user = SimpleNamespace(send_json=AsyncMock()), {"id": "steve"}
    check.held = True
    send = asyncio.create_task(ws_mod._handle_message(socket, user, "steve", {
        "thread_id": "main-1", "input_id": "input-1", "content": "hello",
    }))
    await check.running()
    live = _LIVE.get("main-1")
    ws_mod._handle_stop(user, "main-1", live.corsia_turn.turn_id, ws=socket)
    await _until(lambda: live.session._closing)
    check.release.set()
    await asyncio.wait_for(send, HANG_GUARD)  # ends normally: neither cancelled nor failed

    sent = [call.args[0] for call in socket.send_json.await_args_list]
    assert [frame for frame in sent if frame["type"] == "error"] == []
    assert live.session.input_frame_log == []
    row = main_db.execute("SELECT delivery_state FROM messages WHERE thread_id='main-1' AND role='user'").fetchone()
    assert row["delivery_state"] == "cancelled"
    await _until(lambda: main_db.execute("SELECT status FROM active_turns").fetchone()["status"] == "cancelled")
    await _until(lambda: _LIVE.get("main-1") is None)  # Stop has finished


@pytest.mark.asyncio
async def test_a_second_message_waits_for_the_first_ones_check(turn, check):
    """The transition lock spans the check, so frames keep the order their messages were admitted in."""
    from subagents.cc_runtime import steer_restart_pending

    steer = await _held_steer(turn, check)
    restart = asyncio.create_task(steer_restart_pending("thread-1", turn.identity.turn_id, "restart"))
    await _until(lambda: _LIVE.lock("thread-1")._waiters)
    assert len(check.threads) == 1, "the second message reached its check while the first one's ran"
    check.release.set()

    await steer
    assert await restart is True
    assert turn.process.texts == ["steer now", "restart"]
    assert [entry["message"]["content"] for entry in turn.session.input_frame_log] == turn.process.texts


@pytest.mark.asyncio
async def test_a_turns_first_message_holds_the_same_lock_through_its_check(
    child_db, fake_claude, check, tmp_path,  # noqa: F811
):
    """The entry point every Turn's first message uses, over a real process."""
    from subagents.cc_runtime import steer_restart_pending

    _seed_parent(child_db, sid="main")
    child_db.execute("UPDATE threads SET model='claude-code/opus' WHERE id='main'")
    child_db.commit()
    check.held = True
    first = asyncio.create_task(feed_main_with_persisted_input(
        "main", "hello", target=cc_target("opus"), turn_id="turn-main", binary=fake_claude,
        claude_dir=str(tmp_path / "claude-home"), broadcast=lambda *_a: None,
    ))
    session = None
    try:
        await check.running()
        session = _LIVE.get("main").session
        restart = asyncio.create_task(steer_restart_pending("main", "turn-main", "restart"))
        await _until(lambda: _LIVE.lock("main")._waiters)
        assert len(check.threads) == 1 and session.input_frame_log == []
        check.release.set()
        await first
        assert await restart is True
        texts = [entry["message"]["content"] for entry in session.input_frame_log]
        assert len(texts) == 2 and "hello" in texts[0] and texts[1] == "restart"
    finally:
        check.release.set()
        if session is not None:
            await session.terminate()
        _LIVE.reset()
