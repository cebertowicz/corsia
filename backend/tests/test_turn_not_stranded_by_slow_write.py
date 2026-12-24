"""#2559: a database write that outlasts its caller must not strand a running Turn.

A write already in a database worker cannot be cancelled: its caller waits for it.
Two paths lost the Turn while it waited: the exit of a Claude Code process whose
tool call sat in such a write, and a send cancelled while its admission committed.
"""

import asyncio
import sqlite3
import threading

import pytest

from cc_runtime_fixtures import StubCCInvocation, _seed_parent, cc_target, child_db  # noqa: F401
from test_cc_tool_failure_fence import _live_with_result_step
from test_cc_tool_result_echo_binding import _seed_thread

pytestmark = pytest.mark.usefixtures("signed_in_defaults")  # a harness turn needs a signed-in Default: no ambient login


def _status(db, turn_id: str) -> str:
    return db.execute("SELECT status FROM active_turns WHERE id=?", (turn_id,)).fetchone()["status"]


async def _until(check, timeout: float = 5.0) -> None:
    async with asyncio.timeout(timeout):
        while not check():
            await asyncio.sleep(0.01)


def _held_after_commit(write, committed: threading.Event, release: threading.Event):
    """``write``, whose database worker stays busy after the commit until released."""
    def held(*args, **kwargs):
        result = write(*args, **kwargs)
        committed.set()
        release.wait(20)
        return result
    return held


@pytest.mark.asyncio
async def test_exit_settles_once_a_tool_stuck_in_a_write_ends(isolated_db, monkeypatch):
    from api import cc_attach
    from infra.database import get_db
    from infra.db_async import run_in_db
    from subagents import cc_process_exit
    from subagents.cc_runtime_state import _LIVE

    db = get_db()
    identity = _seed_thread(db)
    broadcast = lambda _thread, _frame: None
    monkeypatch.setattr("infra.state.broadcast_to_thread", broadcast)
    monkeypatch.setattr(cc_process_exit, "_CLOSE_LIVE_TIMEOUT_S", 0.05)
    live = await _live_with_result_step(db, identity, broadcast, [])
    writing, release = threading.Event(), threading.Event()

    def slow_write():
        writing.set()
        release.wait(20)

    class Registry:
        def get(self, _name):
            return None

        async def execute(self, _name, _arguments):
            await run_in_db(slow_write)
            return "done"

    live.tool_registry = Registry()
    tool = asyncio.create_task(cc_attach._execute_admitted_tool(live, "thread-1", {
        "name": "read_file", "arguments": {"path": "file.txt"},
        "invocation_id": "invocation", "provider_tool_call_id": "call",
    }))
    try:
        await _until(writing.is_set)
        live.session._proc.kill()
        await _until(lambda: live.session._reader.done())
        assert _status(db, identity.turn_id) == "running", "the write is still in flight"
        release.set()
        await asyncio.gather(tool, return_exceptions=True)
        await _until(lambda: _status(db, identity.turn_id) != "running")
        assert _status(db, identity.turn_id) == "error"
        await _until(lambda: _LIVE.get("thread-1") is None)
    finally:
        release.set()
        await asyncio.gather(tool, return_exceptions=True)
        await live.session.terminate()
        _LIVE.pop("thread-1", None)
        db.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("save_ends", ["within_the_wait", "after_the_wait"])
async def test_exit_settles_when_the_tool_was_saving_its_result(isolated_db, monkeypatch, save_ends):
    """The cut-off save succeeds and its result joins the remembered exit, which must still settle."""
    from api import cc_attach
    from infra.database import get_db
    from subagents import cc_process_exit, harness_tool_bridge
    from subagents.cc_runtime_state import _LIVE

    db = get_db()
    identity = _seed_thread(db)
    broadcast = lambda _thread, _frame: None
    monkeypatch.setattr("infra.state.broadcast_to_thread", broadcast)
    if save_ends == "after_the_wait":
        monkeypatch.setattr(cc_process_exit, "_CLOSE_LIVE_TIMEOUT_S", 0.05)
    live = await _live_with_result_step(db, identity, broadcast, [])
    saved, release = threading.Event(), threading.Event()
    save = _held_after_commit(harness_tool_bridge._persist_delivery, saved, release)
    monkeypatch.setattr(harness_tool_bridge, "_persist_delivery", save)
    tool = asyncio.create_task(cc_attach._execute_admitted_tool(live, "thread-1", {
        "name": "read_file", "arguments": {"path": "file.txt"},
        "invocation_id": "invocation", "provider_tool_call_id": "call",
    }))
    try:
        await _until(saved.is_set)
        live.session._proc.kill()
        await _until(lambda: live.pending_process_exit is not None)
        if save_ends == "after_the_wait":
            await _until(lambda: live.session._reader.done())
        assert _status(db, identity.turn_id) == "running", "the save is still in flight"
        release.set()
        await asyncio.gather(tool, return_exceptions=True)
        await _until(lambda: _status(db, identity.turn_id) != "running")
        assert _status(db, identity.turn_id) == "error"
        await _until(lambda: _LIVE.get("thread-1") is None)
    finally:
        release.set()
        await asyncio.gather(tool, return_exceptions=True)
        await live.session.terminate()
        _LIVE.pop("thread-1", None)
        db.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("step", ["admission", "publication", "idle_start", "eval"])
async def test_cancelled_starter_ends_the_turn_it_claimed(isolated_db, monkeypatch, step):
    """Whatever step the cancellation lands on, the committed Turn is ended."""
    from eval.endpoint import run_eval_turn
    from infra import input_preparation, send_service, thread_driver, thread_execution, thread_inputs
    from infra.database import get_db

    db = get_db()
    db.execute(
        "INSERT INTO threads (id,user_id,model,created_at,updated_at) "
        "VALUES ('target','user-1','claude-code/sonnet','t','t')"
    )
    db.commit()
    row = dict(db.execute("SELECT * FROM threads WHERE id='target'").fetchone())
    committed, release = threading.Event(), threading.Event()

    def slow(write):
        return _held_after_commit(write, committed, release)

    async def slow_publication(_thread_id):
        committed.set()
        await asyncio.sleep(20)

    if step == "idle_start":
        from infra.input_admission import accept_thread_input

        accept_thread_input(
            "target", role="user", content="hello", intent="apply_now",
            message_id="input-1", created_at="t", db=db,
        )
        db.commit()
        monkeypatch.setattr(thread_inputs, "start_idle_turn", slow(thread_inputs.start_idle_turn))
        starting = thread_execution.drive_idle_thread("target")
    elif step == "eval":
        monkeypatch.setattr(thread_driver, "admit_input", slow(thread_driver.admit_input))
        starting = run_eval_turn(
            thread_id="target", thread_row=row, prompt="hello", model="claude-code/sonnet", timeout_seconds=5,
        )
    else:
        if step == "admission":
            monkeypatch.setattr(input_preparation, "admit_input", slow(input_preparation.admit_input))
        else:
            monkeypatch.setattr(send_service, "broadcast_newest_error", slow_publication)
        starting = send_service.send_thread_input(
            "target", row, "hello", input_id="input-1", native_mode="delegation",
        )
    send = asyncio.create_task(starting)
    try:
        await _until(committed.is_set)
        send.cancel()
        await asyncio.sleep(0.05)
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await send
        turn = db.execute("SELECT id FROM active_turns WHERE thread_id='target'").fetchone()
        assert turn is not None, "the write committed a Turn"
        assert _status(db, turn["id"]) == "cancelled"
    finally:
        release.set()
        await asyncio.gather(send, return_exceptions=True)
        db.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(("lost_at", "status"), [("admission", "cancelled"), ("marker", "error")])
async def test_failed_child_start_ends_the_turn_it_claimed(child_db, monkeypatch, lost_at, status):  # noqa: F811
    """A child's first Turn is committed before its process owns it: a start lost there ends it."""
    from subagents import cc_runtime, cc_spawn

    class Session(StubCCInvocation):
        returncode = None

        def __init__(self, **kwargs):
            self.mcp_config = kwargs["mcp_config"]

        async def start(self):
            return None

        async def terminate(self):
            self.returncode = 0

    def locked(*_args, **_kwargs):
        raise sqlite3.OperationalError("database is locked")

    committed, release = threading.Event(), threading.Event()
    monkeypatch.setattr(cc_spawn, "CCStreamSession", Session)
    monkeypatch.setattr(cc_spawn, "_validate_working_dir", lambda *_args: None)
    if lost_at == "admission":
        monkeypatch.setattr(cc_spawn, "admit_input", _held_after_commit(cc_spawn.admit_input, committed, release))
    else:
        monkeypatch.setattr(cc_spawn, "persist_subagent_marker", locked)
    _seed_parent(child_db)
    start = asyncio.create_task(cc_runtime.spawn(
        "parent", "task", binary="claude", target=cc_target("sonnet"), broadcast=lambda *_args: None,
    ))
    try:
        if lost_at == "admission":
            await _until(committed.is_set)
            start.cancel()
            await asyncio.sleep(0.05)
            release.set()
        with pytest.raises(asyncio.CancelledError if lost_at == "admission" else sqlite3.OperationalError):
            await start
        turn = child_db.execute("SELECT id FROM active_turns WHERE thread_id != 'parent'").fetchone()
        assert turn is not None, "the write committed a Turn"
        assert _status(child_db, turn["id"]) == status
    finally:
        release.set()
        await asyncio.gather(start, return_exceptions=True)
        cc_runtime._LIVE.reset()
