"""What a stop does with the Turn it interrupts, and with the message queued behind it (#4622).

The runtimes' own shutdown and the whole startup recovery pass are real. The provider
processes are stand-ins, and nothing is sent to a model.
"""
from __future__ import annotations

import asyncio
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock

from loguru import logger
import pytest

from tests.background_tasks_helpers import _HANG_GUARD_SECONDS, drained  # noqa: F401
from tests.test_shutdown_keeps_claimed_input import (  # noqa: F401
    THREAD, _native, _next_startup, _shut_down, thread,
)

pytestmark = pytest.mark.usefixtures("signed_in_defaults")


def _rows(sql: str) -> list[tuple]:
    from infra.database import get_db

    db = get_db()
    try:
        return [tuple(row) for row in db.execute(sql)]
    finally:
        db.close()


def _claimed_by_next_startup() -> list[str]:
    """Every input the next startup takes again, once each.

    A running Turn's input rides the successor its settlement returns; an idle thread's starts a
    Turn of its own. Reading only the second misses the first.
    """
    recovered = _next_startup()
    batches = [*recovered.batches, *(s.successor for s in recovered.settlements)]
    return [item.message_id for batch in batches if batch is not None for item in batch.items]


def _wakes() -> int:
    """Recovery and resume inputs in the message queue, whatever their state."""
    return _rows("SELECT COUNT(*) FROM messages WHERE json_valid(metadata) AND "
                 "json_extract(metadata,'$.kind') IN ('restart_recovery','restart_resume')")[0][0]


def _send(message_id: str, turn_id: str, *, intent: str = "queue_after_turn", metadata: dict | None = None):
    from infra.thread_driver import admit_input

    return admit_input(THREAD, role="user", content=message_id, intent=intent, message_id=message_id,
                       turn_id=turn_id, boot_epoch="this-boot", admitted_at="t1", metadata=metadata,
                       materialize_passive_digest=False).batch


def _claude_turn(metadata: dict | None = None, outcome: str = "accepted") -> str:
    from infra.input_writes import begin_batch_write, settle_batch_write
    from infra.thread_input_types import TurnIdentity
    from subagents.cc_runtime_state import _LIVE, _Live

    batch = _send("first", "stopped-turn", intent="apply_now", metadata=metadata)
    begin_batch_write(batch, attempt_id="write", started_at="t1")
    settle_batch_write("write", outcome=outcome)
    _LIVE.put(THREAD, _Live(
        session=SimpleNamespace(terminate=AsyncMock()), parent_thread_id=None, name="cc",
        corsia_turn=TurnIdentity(batch.turn_id, batch.turn_order), turn_active=True,
    ))
    return batch.turn_id


async def _open_turn(harness: str, monkeypatch, row: dict) -> str:
    """One running Turn whose provider has its input."""
    if harness == "claude-code":
        return _claude_turn()
    if harness == "codex":
        from codex_runtime_fixtures import _active_live, _FenceSession
        from infra.database import get_db

        db = get_db()
        db.execute("DELETE FROM threads WHERE id=?", (THREAD,))
        db.commit()
        db.close()
        return _active_live(THREAD, _FenceSession(THREAD, request_idle=True), pending_tool=False).corsia_turn.turn_id
    from core import native_turn_runtime
    from infra.background_tasks import track_background_task
    from infra.turn_admission_driver import drive_turn_admission

    _native(monkeypatch, row)
    reached = asyncio.Event()

    async def during_the_response(*_args, on_provider_response, on_step, cancel_event, **_kwargs):
        await on_provider_response()
        reached.set()
        await cancel_event.wait()
        await on_step("turn_cancelled", {})

    monkeypatch.setattr(native_turn_runtime, "run_turn_with_steps", during_the_response)
    batch = _send("first", "stopped-turn", intent="apply_now")
    track_background_task(asyncio.create_task(drive_turn_admission(batch)))
    await asyncio.wait_for(reached.wait(), _HANG_GUARD_SECONDS)
    return batch.turn_id


async def _stop_process() -> None:
    """Stop the runtimes in the order ``lifespan`` does, the loop already let go."""
    import infra.app_loop as app_loop
    from subagents import cc_shutdown, codex_runtime

    app_loop.capture(asyncio.get_running_loop())
    app_loop.clear()
    await codex_runtime.shutdown_all()
    await cc_shutdown.shutdown_all()
    await _shut_down()


async def _start_again(monkeypatch, boot: str = "next-boot", *, told_to_stop: bool = False):
    """The whole durable startup pass, as a new process: one nothing has told to stop, unless asked."""
    import infra.app_loop as app_loop
    from automation.restart_startup import reconcile_startup_continuity

    app_loop.capture(asyncio.get_running_loop())
    if told_to_stop:
        app_loop.begin_shutdown()
    monkeypatch.setattr("core.turn_core.BOOT_EPOCH", boot)
    recovered, _wakes_for, _ = await reconcile_startup_continuity(logger)
    return recovered


@pytest.fixture(autouse=True)
def _no_runtime_left():
    from codex_runtime_fixtures import _reset_runtime
    from infra import shutdown_claims
    from subagents.cc_runtime_state import _LIVE

    yield
    shutdown_claims._CUT_OFF.clear()  # a real one ends with its process
    _LIVE.pop(THREAD, None)
    _reset_runtime()


@pytest.mark.asyncio
@pytest.mark.parametrize("harness", ["claude-code", "codex", "native"])
async def test_a_stop_ends_the_turn_and_its_queued_message_runs_once(
    thread, drained, monkeypatch, harness,  # noqa: F811
):
    """With no tool call for the signal to end, nothing resumes the Turn."""
    turn_id = await _open_turn(harness, monkeypatch, thread)
    _send("second", "unused")
    await _stop_process()

    assert _rows("SELECT id,status FROM active_turns") == [(turn_id, "cancelled")]
    assert _rows("SELECT delivery_state,active_turn_id FROM messages WHERE id='second'") == [("queued", None)]
    recovered = await _start_again(monkeypatch)
    assert [[item.message_id for item in batch.items] for batch in recovered.batches] == [["second"]]
    assert (recovered.settlements, _wakes()) == ((), 0)


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["once", "asked-to-resume", "is-a-recovery", "ambiguous-input"])
async def test_a_turn_whose_call_the_stop_ended_is_woken_at_most_once(
    thread, drained, monkeypatch, case,  # noqa: F811
):
    from automation import restart_wakes, self_restart
    from infra.shutdown_claims import cut_off

    turn_id = _claude_turn({"kind": "restart_recovery"} if case == "is-a-recovery" else None,
                           "ambiguous" if case == "ambiguous-input" else "accepted")
    if case == "asked-to-resume":
        operation = self_restart.try_acquire(None, None, None, None, "test restart")
        for before, after in (("holding", "steering"), ("steering", "draining")):
            assert self_restart.transition_operation(operation, expected=before, target=after)
        restart_wakes.register_restart_resume(THREAD, turn_id)
    cut_off(turn_id)
    await _stop_process()
    # Nothing may answer a message that may not have arrived, so that Turn ends here.
    left = case != "ambiguous-input"
    assert _rows("SELECT status FROM active_turns") == [("running" if left else "cancelled",)]

    for _ in range(2):  # the same boot again adds nothing
        await _start_again(monkeypatch)
        assert _rows(f"SELECT status FROM active_turns WHERE id='{turn_id}'") == [("error" if left else "cancelled",)]
        # A recovery Turn's one wake is the input that started it.
        assert _wakes() == (1 if left else 0)


@pytest.mark.asyncio
async def test_a_drained_restart_resumes_nothing_and_runs_the_held_message(
    thread, drained, monkeypatch,  # noqa: F811
):
    """With no Turn running at the stop, an update does what it did before."""
    from automation import self_restart

    operation = self_restart.try_acquire(None, None, None, None, "test restart")
    for before, after in (("holding", "steering"), ("steering", "draining"), ("draining", "ready")):
        assert self_restart.transition_operation(operation, expected=before, target=after)
    assert _send("held", "unused", intent="apply_now") is None
    await _stop_process()
    assert _rows("SELECT COUNT(*) FROM active_turns") == [(0,)]
    recovered = await _start_again(monkeypatch)
    assert [[item.message_id for item in batch.items] for batch in recovered.batches] == [["held"]]
    assert (recovered.settlements, _wakes()) == ((), 0)


@pytest.mark.asyncio
@pytest.mark.parametrize("told_to_stop", [False, True], ids=["crashed", "told-to-stop"])
async def test_a_startup_that_ends_early_keeps_the_message_for_the_next_one(
    thread, drained, monkeypatch, told_to_stop,  # noqa: F811
):
    """The signal can land before recovery runs. The message is then as safe as after a crash there."""
    dead = _send("first", "dead-turn", intent="apply_now").turn_id
    for boot in ("early-boot", "next-boot"):
        await _start_again(monkeypatch, boot, told_to_stop=told_to_stop and boot == "early-boot")
        ((owner, owner_boot),) = _rows("SELECT id,boot_epoch FROM active_turns WHERE status='running'")
        assert (owner != dead, owner_boot) == (True, boot)
        assert _rows("SELECT delivery_state,active_turn_id FROM messages WHERE id='first'") == [("queued", owner)]
        # The interrupted Turn is woken for once, however many startups follow.
        assert _rows(f"SELECT reason,status FROM restart_wake_registrations WHERE turn_id='{dead}'") == [
            ("restart_recovery", "woken")]
        assert _wakes() == (1 if boot == "early-boot" else 2)  # the early startup's own Turn is the second


class _Pipe:
    """Stands in for the provider process's stdin, and records every frame written to it."""

    def __init__(self) -> None:
        self.written: list[bytes] = []
        self._closing = False

    def write(self, frame: bytes) -> None:
        self.written.append(frame)

    def is_closing(self) -> bool:
        return self._closing

    def close(self) -> None:
        self._closing = True

    async def drain(self) -> None:
        return None


class _Provider:
    """A process stand-in: alive, with a pipe, and nothing to read from it.

    ``hold_exit`` keeps the exit unpublished, as a killed process does until its
    ``wait()`` is reaped: ``returncode`` stays None and the killer waits.
    """

    def __init__(self, *, hold_exit: bool = False) -> None:
        self.stdin = _Pipe()
        self.returncode = None
        self.kills = 0
        self.hold_exit = hold_exit
        self.exiting = asyncio.Event()
        self.exit_released = asyncio.Event()

    def kill(self) -> None:
        self.kills += 1

    def let_exit(self) -> None:
        self.exit_released.set()

    async def wait(self) -> int:
        self.exiting.set()
        if self.hold_exit:
            await self.exit_released.wait()
        self.returncode = -9
        return self.returncode


@pytest.mark.asyncio
async def test_shutdown_waits_behind_a_feed_already_in_its_account_check(
    thread, drained, monkeypatch,
):
    """A shutdown cannot close a session under a feed that is already in its account check.

    The feed holds ``event_lock`` across the check and ``prepare_live_close`` needs that same
    lock, so the real ``shutdown_all`` waits behind it. The frame then goes out, and the write
    the provider never acknowledged is settled ambiguous, which nothing resends.
    """
    from infra.input_writes import fence_batch_write
    from infra.thread_input_types import TurnIdentity
    from subagents import cc_accept, cc_shutdown, vendor_write_admission
    from subagents.cc_runtime_state import _LIVE, _Live
    from subagents.cc_stream import CCStreamSession

    batch = _send("first", "closing-turn", intent="apply_now")
    # Production fences the write before it dispatches the feed (infra.input_writes).
    await fence_batch_write(batch, attempt_id="write", started_at="t1")

    provider = _Provider()
    session = CCStreamSession(binary="claude", session_id="s1", corsia_thread_id=THREAD)
    session._proc = provider
    live = _Live(
        session=session, parent_thread_id=None, name="cc",
        corsia_turn=TurnIdentity(batch.turn_id, batch.turn_order), turn_active=True,
    )
    _LIVE.put(THREAD, live)

    entered, release = threading.Event(), threading.Event()
    closing_at_release: list[bool] = []

    def held_account_check(checked, _provider_name):
        entered.set()
        assert release.wait(_HANG_GUARD_SECONDS), "the account check was never released"
        closing_at_release.append(checked._closing)  # as the check returns, not as it began
        return "acct-1"

    monkeypatch.setattr(vendor_write_admission, "require_session_write", held_account_check)

    settled: list[str] = []

    async def settle_terminal(outcome, _error):
        settled.append(outcome)

    feed = asyncio.create_task(cc_accept._feed_frame(
        THREAD, live, SimpleNamespace(turn_text="first"),
        cc_accept._DeliveryObservation(lambda: None),
        settle_delivery=None, settle_delivery_terminal=settle_terminal,
        identity=live.corsia_turn, bcast=lambda _sid, _message: None,
        media_projection=None, input_message_id="first",
    ))
    await asyncio.to_thread(entered.wait, _HANG_GUARD_SECONDS)
    shutdown = asyncio.create_task(cc_shutdown.shutdown_all())
    await asyncio.sleep(0)  # the shutdown reaches the lock this feed holds, and waits there
    assert not shutdown.done(), "shutdown finished before the account check returned"
    release.set()

    feed_error = None
    try:
        await feed
    except BaseException as exc:  # noqa: BLE001 - the test reports whatever the feed raised
        feed_error = exc
    await shutdown

    # What happens: nothing refused the feed, so its frame reached the process.
    turns = _rows("SELECT status FROM active_turns")
    inputs = _rows(
        "SELECT delivery_state,write_started_at,write_outcome FROM messages WHERE id='first'"
    )
    observed = (
        f"closing_at_release={closing_at_release} frames={len(provider.stdin.written)} "
        f"settled={settled} feed_error={feed_error!r} turns={turns} inputs={inputs}"
    )
    assert closing_at_release == [False], f"the check saw a closing session: {observed}"
    assert feed_error is None, f"the feed was refused: {observed}"
    assert len(provider.stdin.written) == 1, observed
    # The write was never acknowledged, so it is settled ambiguous and never resent, and the
    # shutdown's own settle ends the Turn cancelled.
    assert turns == [("cancelled",)], observed
    assert inputs == [("ambiguous", "t1", "ambiguous")], observed


@pytest.mark.asyncio
@pytest.mark.parametrize("told_to_stop", [True, False], ids=["shutdown", "closed-other-way"])
async def test_a_first_message_refused_by_a_closing_session(
    thread, drained, monkeypatch, told_to_stop,  # noqa: F811
):
    """A frame a closing session refuses before its write (#5359).

    ``prepare_live_close`` holds ``event_lock`` only to quarantine, then releases it, and
    ``terminate`` waits for the process to exit without it. So a first message fed in that wait
    gets the lock at once and meets a session that is closing. At a shutdown nothing reached
    the provider, so the refusal is a cancellation: the Turn keeps its place and the next
    startup claims the input. Closed any other way, the same refusal is the error it was.

    The account check is a stand-in. This database has no configured account, so the real one
    refuses first for a reason that has nothing to do with the session's state.
    """
    import infra.app_loop as app_loop
    from infra.db_async import run_in_db
    from infra.input_writes import dispatch_fenced_batch, lift_batch_fence
    from infra.provider_write_evidence import ProviderWriteEvidence
    from infra.shutdown_claims import shutdown_cancelled
    from infra.thread_input_types import TurnIdentity
    from subagents import cc_accept, cc_shutdown, vendor_write_admission
    from subagents.cc_process_exit import _CommittedTerminalFailure
    from subagents.cc_runtime_state import _LIVE, _Live
    from subagents.cc_stream import CCStreamSession

    # The input is admitted while the process still takes work: from the mark on, admit_input
    # holds new Turns for the next startup (infra.thread_driver), so the window is an input
    # already claimed and past its dispatch's own shutting_down() check.
    batch = _send("first", "closing-turn", intent="apply_now")
    identity = TurnIdentity(batch.turn_id, batch.turn_order)

    monkeypatch.setattr(
        vendor_write_admission, "require_session_write",
        lambda _session, _provider: "acct-1",
    )

    provider = _Provider(hold_exit=True)
    session = CCStreamSession(binary="claude", session_id="s1", corsia_thread_id=THREAD)
    session._proc = provider
    live = _Live(
        session=session, parent_thread_id=None, name="cc",
        corsia_turn=None, turn_active=False,
    )
    _LIVE.put(THREAD, live)

    shutdown = None
    if told_to_stop:
        # The real mark of a stopping process, undone after the test.
        monkeypatch.setattr(app_loop, "_LOOP", asyncio.get_running_loop())
        monkeypatch.setattr(app_loop, "_ENDING", None)
        app_loop.begin_shutdown()
        assert app_loop.shutting_down()
        # The real shutdown reaches terminate, which closes the session and waits for the exit.
        shutdown = asyncio.create_task(cc_shutdown.shutdown_all())
        await asyncio.wait_for(provider.exiting.wait(), _HANG_GUARD_SECONDS)
    else:
        closing = asyncio.create_task(session.terminate())
        await asyncio.wait_for(provider.exiting.wait(), _HANG_GUARD_SECONDS)
        provider.let_exit()
        await closing
    assert session._closing is True
    assert provider.kills == 1

    frame = SimpleNamespace(  # the shape build_cc_user_frame returns
        turn_text="first", snapshot_id="snap-1",
        snapshot=SimpleNamespace(to_dict=lambda: {}), continuity_accounting=None,
    )
    settled: list[str] = []

    async def settle_terminal(outcome, error):
        """What the caller's own settle does: lift the fence for a shutdown's cancel."""
        settled.append(outcome)
        if shutdown_cancelled(outcome, error):
            await run_in_db(lift_batch_fence, batch, attempt_id="write")

    evidence = ProviderWriteEvidence()

    async def dispatch(write_evidence):
        return await cc_accept.accept_reconstructed_input(
            THREAD, live, frame, turn_id=batch.turn_id,
            mark_accepted=write_evidence.mark_accepted,
            mark_ambiguous=write_evidence.mark_ambiguous,
            settle_delivery_terminal=settle_terminal,
            transfer_delivery_to_turn=write_evidence.transfer_to_turn,
            preadmitted_turn=identity,
            bcast=lambda _sid, _message: None,
        )

    feed = asyncio.create_task(dispatch_fenced_batch(
        batch, dispatch, attempt_id="write", started_at="t1", evidence=evidence,
    ))
    feed_error = None
    try:
        await asyncio.wait_for(feed, _HANG_GUARD_SECONDS)
    except BaseException as exc:  # noqa: BLE001 - the test reports what the feed raised
        feed_error = exc
    shutdown_error = None
    if shutdown is not None:
        provider.let_exit()
        try:
            await asyncio.wait_for(shutdown, _HANG_GUARD_SECONDS)
        except BaseException as exc:  # noqa: BLE001 - what the shutdown did is a fact too
            shutdown_error = f"{type(exc).__name__}: {exc}"

    turns = _rows("SELECT status FROM active_turns")
    inputs = _rows(
        "SELECT delivery_state,write_started_at,write_outcome FROM messages WHERE id='first'"
    )
    observed = (
        f"closing={session._closing} kills={provider.kills} frames={len(provider.stdin.written)} "
        f"settled={settled} feed_error={type(feed_error).__name__}: {feed_error} "
        f"shutdown_error={shutdown_error} turns={turns} inputs={inputs}"
    )
    assert provider.stdin.written == [], f"a frame reached the process: {observed}"
    if told_to_stop:
        # Nothing was written, so the Turn keeps its place for the next startup to claim.
        assert isinstance(feed_error, _CommittedTerminalFailure), observed
        assert isinstance(feed_error.__cause__, asyncio.CancelledError), observed
        assert turns == [("running",)], observed
        assert inputs == [("queued", None, None)], observed
        # Last: what the shutdown made of the live the feed had bound a Turn to. It retires it
        # without ending the Turn, and raises nothing.
        assert shutdown_error is None, observed
        assert _LIVE.ids() == (), f"the shutdown kept the live: {observed}"
        claimed = _claimed_by_next_startup()
        assert claimed == ["first"], f"the next startup claimed {claimed}: {observed}"
    else:
        # Closed for no shutdown's reason, the refusal ends the Turn as it always did.
        assert isinstance(feed_error, _CommittedTerminalFailure), observed
        assert isinstance(feed_error.__cause__, RuntimeError), observed
        assert turns == [("error",)], observed
        assert inputs != [("queued", None, None)], observed
        assert _claimed_by_next_startup() == [], observed


@pytest.mark.asyncio
async def test_a_shutdown_retires_a_turn_bound_while_its_frame_waits(
    thread, drained, monkeypatch,
):
    """The shutdown finalizes a Turn whose frame has not fed yet (#5359).

    The window is between the bind and the frame: the Turn is bound and active, the frame has
    not taken ``event_lock``, and the close has already waited out the process's exit. The
    shutdown reads the identity again, so it retires this live, writes no frame, and leaves the
    input for the next startup to claim exactly once.

    The hold is at the Stop boundary production passes between those two points (``cc_feed``),
    so the bind, the close and the finalize are all the real ones.
    """
    import infra.app_loop as app_loop
    from infra.db_async import run_in_db
    from infra.input_writes import dispatch_fenced_batch, lift_batch_fence
    from infra.provider_write_evidence import ProviderWriteEvidence
    from infra.shutdown_claims import shutdown_cancelled
    from infra.thread_input_types import TurnIdentity
    from subagents import cc_accept, cc_shutdown, vendor_write_admission
    from subagents.cc_runtime_state import _LIVE, _Live
    from subagents.cc_stream import CCStreamSession

    batch = _send("first", "closing-turn", intent="apply_now")
    identity = TurnIdentity(batch.turn_id, batch.turn_order)

    monkeypatch.setattr(
        vendor_write_admission, "require_session_write",
        lambda _session, _provider: "acct-1",
    )

    provider = _Provider(hold_exit=True)
    session = CCStreamSession(binary="claude", session_id="s1", corsia_thread_id=THREAD)
    session._proc = provider
    live = _Live(
        session=session, parent_thread_id=None, name="cc",
        corsia_turn=None, turn_active=False,
    )
    _LIVE.put(THREAD, live)

    monkeypatch.setattr(app_loop, "_LOOP", asyncio.get_running_loop())
    monkeypatch.setattr(app_loop, "_ENDING", None)
    app_loop.begin_shutdown()
    assert app_loop.shutting_down()
    shutdown = asyncio.create_task(cc_shutdown.shutdown_all())
    await asyncio.wait_for(provider.exiting.wait(), _HANG_GUARD_SECONDS)
    assert session._closing is True

    frame = SimpleNamespace(
        turn_text="first", snapshot_id="snap-1",
        snapshot=SimpleNamespace(to_dict=lambda: {}), continuity_accounting=None,
    )
    bound, release_feed = asyncio.Event(), asyncio.Event()

    async def stop_boundary(_live, _identity):
        """Held here, after the bind and before the frame's lock: the close goes on past it."""
        bound.set()
        await release_feed.wait()
        return _live, frame

    settled: list[str] = []

    async def settle_terminal(outcome, error):
        settled.append(outcome)
        if shutdown_cancelled(outcome, error):
            await run_in_db(lift_batch_fence, batch, attempt_id="write")

    async def dispatch(write_evidence):
        return await cc_accept.accept_reconstructed_input(
            THREAD, live, frame, turn_id=batch.turn_id,
            mark_accepted=write_evidence.mark_accepted,
            mark_ambiguous=write_evidence.mark_ambiguous,
            settle_delivery_terminal=settle_terminal,
            transfer_delivery_to_turn=write_evidence.transfer_to_turn,
            preadmitted_turn=identity, before_provider_write=stop_boundary,
            bcast=lambda _sid, _message: None,
        )

    feed = asyncio.create_task(dispatch_fenced_batch(
        batch, dispatch, attempt_id="write", started_at="t1",
        evidence=ProviderWriteEvidence(),
    ))
    await asyncio.wait_for(bound.wait(), _HANG_GUARD_SECONDS)
    assert live.corsia_turn == identity, "the feed never bound the Turn"
    assert live.turn_active, "the bound Turn is not active"
    assert not live.event_lock.locked(), "the frame already took the lock"

    provider.let_exit()  # the close, waiting for the exit, may now go on to the finalize
    shutdown_error = None
    try:
        await asyncio.wait_for(shutdown, _HANG_GUARD_SECONDS)
    except BaseException as exc:  # noqa: BLE001 - what the shutdown did is a fact too
        shutdown_error = f"{type(exc).__name__}: {exc}"

    release_feed.set()
    feed_error = None
    try:
        await asyncio.wait_for(feed, _HANG_GUARD_SECONDS)
    except BaseException as exc:  # noqa: BLE001 - the test reports what the feed raised
        feed_error = exc

    turns = _rows("SELECT status FROM active_turns")
    inputs = _rows(
        "SELECT delivery_state,write_started_at,write_outcome FROM messages WHERE id='first'"
    )
    observed = (
        f"frames={len(provider.stdin.written)} settled={settled} "
        f"shutdown_error={shutdown_error} feed_error={type(feed_error).__name__}: {feed_error} "
        f"turn_active={live.turn_active} live={_LIVE.ids()} turns={turns} inputs={inputs}"
    )
    assert provider.stdin.written == [], f"a frame reached the process: {observed}"
    assert shutdown_error is None, f"the shutdown raised: {observed}"
    # The finalize retires the live and ends nothing: the Turn keeps its place, its input keeps
    # its claim, and the next startup takes it once — not zero times and not twice.
    assert _LIVE.ids() == (), f"the shutdown kept the live: {observed}"
    assert turns == [("running",)], f"the finalize ended the Turn: {observed}"
    assert inputs == [("queued", None, None)], f"the input lost its claim: {observed}"
    claimed = _claimed_by_next_startup()
    assert claimed == ["first"], f"the next startup claimed {claimed}: {observed}"
