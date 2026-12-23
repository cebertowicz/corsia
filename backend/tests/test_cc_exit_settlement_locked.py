"""#646: a refused (locked) terminal write must not strand a Claude Code Turn.

The lock is injected at the shared terminal write (``finish_turn``), the one
every harness and Stop path goes through, so these tests exercise the shared
retry rather than any Claude Code-specific one.
"""

import asyncio
import sqlite3

import pytest

from test_cc_tool_failure_fence import _live_with_result_step
from test_cc_tool_result_echo_binding import _seed_thread

pytestmark = pytest.mark.usefixtures("signed_in_defaults")  # a harness turn needs a signed-in Default: no ambient login


@pytest.fixture(autouse=True)
def restore_process_owner_admission():
    """Return the process-wide owner to its prior admission state after each test."""
    from tools import shell

    owner = shell.PROCESS_OWNER
    closed_turns = owner._closed_turns.copy()
    closed_leases = owner._closed_leases.copy()
    closing_threads = owner._closing_threads.copy()
    yield
    owner._closed_turns = closed_turns
    owner._closed_leases = closed_leases
    owner._closing_threads = closing_threads


class _Harness:
    """One live CC handle whose terminal write refuses while ``locked`` is set."""

    def __init__(self, monkeypatch, db, live, identity):
        from infra import lock_retry, thread_driver

        self.db, self.live, self.identity = db, live, identity
        self.locked = True
        self.refusals = 0
        real = thread_driver.write_transaction

        def write_transaction(db, *, scope):
            if scope == "finish_turn" and self.locked:
                self.refusals += 1
                error = sqlite3.OperationalError("database is locked")
                error.sqlite_errorcode = sqlite3.SQLITE_BUSY
                raise error
            return real(db, scope=scope)

        monkeypatch.setattr(thread_driver, "write_transaction", write_transaction)
        monkeypatch.setattr(lock_retry, "FIRST_DELAY_S", 0.05)
        monkeypatch.setattr(lock_retry, "MAX_DELAY_S", 0.2)

    def status(self) -> str:
        return self.db.execute(
            "SELECT status FROM active_turns WHERE id=?", (self.identity.turn_id,),
        ).fetchone()["status"]

    async def refused(self, count: int = 1, timeout: float = 5.0) -> None:
        async with asyncio.timeout(timeout):
            while self.refusals < count:
                await asyncio.sleep(0.01)

    async def until_terminal(self, timeout: float = 10.0) -> str:
        async with asyncio.timeout(timeout):
            while self.status() == "running":
                await asyncio.sleep(0.05)
        return self.status()


@pytest.fixture
async def harness(isolated_db, monkeypatch):
    from infra.database import get_db
    from subagents.cc_runtime_state import _LIVE

    db = get_db()
    identity = _seed_thread(db)
    broadcast = lambda _thread, _frame: None
    monkeypatch.setattr("infra.state.broadcast_to_thread", broadcast)
    live = await _live_with_result_step(db, identity, broadcast, [], with_step=False)
    held = _Harness(monkeypatch, db, live, identity)
    yield held
    held.locked = False  # a failed test must not leave the reader retrying
    await live.session.terminate()
    _LIVE.pop("thread-1", None)
    db.close()


@pytest.mark.asyncio
async def test_locked_exit_settlement_still_terminalizes_the_turn(harness):
    harness.live.session._proc.kill()
    await harness.refused()
    harness.locked = False
    assert await harness.until_terminal() == "error"


@pytest.mark.asyncio
async def test_lock_held_through_retries_then_clears_starts_the_queued_input(
    harness, monkeypatch,
):
    from core.turn_core import BOOT_EPOCH
    from infra import thread_execution
    from infra.thread_driver import admit_input

    driven = []

    async def capture(settlement):
        driven.append(settlement)

    monkeypatch.setattr(thread_execution, "drive_terminal_settlement", capture)
    queued = admit_input(
        "thread-1", role="user", content="next", intent="apply_now",
        message_id="queued-input", turn_id="turn-2", boot_epoch=BOOT_EPOCH,
        admitted_at="t", db=harness.db,
    )
    assert queued.batch is None
    harness.live.session._proc.kill()
    # More refusals than the removed three-attempt ladder could absorb.
    await harness.refused(4)
    assert harness.status() == "running" and not driven
    harness.locked = False
    assert await harness.until_terminal() == "error"
    async with asyncio.timeout(5):
        while not driven:
            await asyncio.sleep(0.01)
    assert driven[0].successor is not None


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["process_exit", "tool_failure", "person_stop"])
async def test_tool_call_outlasting_the_close_budget_still_ends_the_turn(
    harness, monkeypatch, route,
):
    """#2559: a call stuck behind a database lock delays the Turn's end, never loses it.

    A person's Stop does not wait for that call, and the call's end adds no second terminal.
    """
    from core.turn_core import BOOT_EPOCH
    from infra import thread_execution
    from infra.thread_driver import admit_input
    from subagents import cc_handle_close, cc_process_exit, live_registry
    from subagents.cc_runtime_quiescence import fence_tool_failure, finish_tool_failure
    from subagents.cc_stream_control import retain_terminal_driver
    from ws.stop_control import do_stop

    harness.locked = False
    live, driven, release = harness.live, [], asyncio.Event()

    async def capture(settlement):
        driven.append(settlement)

    async def uninterruptible_call():
        while not release.is_set():
            try:
                await release.wait()
            except asyncio.CancelledError:
                continue

    monkeypatch.setattr(thread_execution, "drive_terminal_settlement", capture)
    for owner in (cc_process_exit, cc_handle_close):
        monkeypatch.setattr(owner, "_CLOSE_LIVE_TIMEOUT_S", 0.3)
    monkeypatch.setattr(live_registry, "STOP_LOCK_TIMEOUT_S", 0.5)
    admit_input(
        "thread-1", role="user", content="next", intent="apply_now",
        message_id="queued-input", turn_id="turn-2", boot_epoch=BOOT_EPOCH,
        admitted_at="t", db=harness.db,
    )
    call = asyncio.create_task(uninterruptible_call())
    live.admitted_tool_tasks.add(call)
    call.add_done_callback(live.admitted_tool_tasks.discard)
    await asyncio.sleep(0)
    try:
        if route != "tool_failure":
            live.session._proc.kill()
        else:  # a sibling call failed while this one still runs
            assert fence_tool_failure("thread-1", live, harness.identity, RuntimeError("tool"))
            retain_terminal_driver(
                live.session, finish_tool_failure("thread-1", live, harness.identity),
            )
        await asyncio.sleep(1)  # well past the close budget
        assert harness.status() == "running" and not driven
        ended = "error"
        if route == "person_stop":
            async def owns_thread(_user, _thread_id):
                return True

            receipt = await do_stop(
                {"id": "user-1"}, "thread-1", None, None, harness.identity.turn_id,
                owns_thread_fn=owns_thread,
            )
            assert receipt.outcome == "stopped" and not call.done()
            ended = "cancelled"
        else:
            release.set()
        assert await harness.until_terminal(5) == ended
        async with asyncio.timeout(5):
            while not driven:
                await asyncio.sleep(0.01)
        release.set()
        await asyncio.wait_for(asyncio.wait({live.session._terminal_driver}), 5)
        assert harness.status() == ended
        assert len(driven) == 1 and driven[0].successor is not None
    finally:
        release.set()
        await call


@pytest.mark.asyncio
async def test_stop_during_the_retry_completes_once_the_lock_clears(harness):
    """Stop waits behind the retrying exit owner; nothing deadlocks or strands."""
    from subagents import cc_stop

    harness.live.session._proc.kill()
    await harness.refused()
    stop = asyncio.ensure_future(
        cc_stop.stop("thread-1", expected_turn_id=harness.identity.turn_id),
    )
    await harness.refused(harness.refusals + 2)
    assert harness.status() == "running"
    harness.locked = False
    await asyncio.wait_for(stop, 10)
    assert await harness.until_terminal(3) in {"error", "cancelled"}


@pytest.mark.asyncio
async def test_locked_settlement_with_close_in_flight_still_terminalizes(harness):
    from subagents.cc_runtime_quiescence import fence_tool_failure, finish_tool_failure
    from subagents.cc_stream_control import retain_terminal_driver

    live, session = harness.live, harness.live.session
    assert fence_tool_failure("thread-1", live, harness.identity, RuntimeError("tool"))
    assert session._closing
    driver = retain_terminal_driver(
        session, finish_tool_failure("thread-1", live, harness.identity),
    )
    await harness.refused(2)
    assert harness.status() == "running"
    harness.locked = False
    await asyncio.wait_for(asyncio.shield(driver), 10)
    assert harness.status() == "error"
