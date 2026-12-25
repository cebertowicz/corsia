"""#1983, #1982: a checkpoint row never stays running without a task that will end it."""

from __future__ import annotations

import asyncio
import logging
import sqlite3
import threading
import time
from dataclasses import replace

import pytest

from app_shutdown_runtime import shutdown_fork_owners
from core import checkpoint_runtime as runtime
from core import fork_runtime
from core.checkpoint_resume import InstalledContinuation, ProviderBoundary, maintain_before_provider_call
from core.checkpoint_wait import CheckpointWaitScope
from core.checkpoint_warm_request import CheckpointAdmission
from core.fork_types import ProviderForkResult
from core.turn_core import commit_turn_terminal
from infra import app_loop, checkpoint_queries, lock_retry
from infra import checkpoints as store
from infra.database import get_db
from infra.input_writes import dispatch_fenced_batch
from infra.thread_driver import admit_input
from infra.thread_driver_types import TerminalResult
from tests.test_checkpoint_model_switch import CheckpointModelSwitchHarness
from tests.test_checkpoint_runtime import _checkpoint, _clean_runtime, _provider, _seed  # noqa: F401

pytestmark = pytest.mark.usefixtures("signed_in_defaults", "isolated_db", "fast_retry")
DISCOVERED_MODELS = {"claude-code": ("openai/test-checkpoint",), "codex": ("openai/test-checkpoint",)}
ERRORS = {
    "lock": lambda: sqlite3.OperationalError("database is locked"),
    "disk_full": lambda: sqlite3.OperationalError("database or disk is full"),
    "other": lambda: ValueError("row could not be read back"),
}


@pytest.fixture
def fast_retry(monkeypatch):
    monkeypatch.setattr(lock_retry, "FIRST_DELAY_S", 0.01)
    monkeypatch.setattr(lock_retry, "MAX_DELAY_S", 0.02)


def _status(checkpoint_id: str) -> str | None:
    record = checkpoint_queries.read(checkpoint_id)
    return None if record is None else record.status


def _fails_with(monkeypatch, error: BaseException) -> None:
    async def invoke(_request, _cancel):
        raise error

    monkeypatch.setattr(runtime, "_invoke", invoke)


def _refuse(monkeypatch, name: str, error: Exception, times: float = 3) -> list[None]:
    """Make the store's ``name`` write raise ``error`` for its first ``times`` calls."""
    real, calls = getattr(store, name), []

    def write(*args, **kwargs):
        calls.append(None)
        if len(calls) <= times:
            raise error
        return real(*args, **kwargs)

    monkeypatch.setattr(store, name, write)
    return calls


async def _start(thread_id: str = "t", checkpoint_id: str = "cp"):
    return await runtime.request_checkpoint(
        _checkpoint(thread_id, checkpoint_id), _provider(thread_id, checkpoint_id),
    )


async def _join(checkpoint_id: str = "cp"):
    return await asyncio.wait_for(runtime.await_checkpoint(checkpoint_id), 10)


class _HeldCreate:
    """Hold the row's create, before or after its commit, until released."""

    def __init__(self, monkeypatch, *, after_commit: bool) -> None:
        self.reached, self.release = threading.Event(), threading.Event()
        real = store.create_running

        def create(*args, **kwargs):
            if after_commit:
                record = real(*args, **kwargs)
            self.reached.set()
            assert self.release.wait(10)
            return record if after_commit else real(*args, **kwargs)

        monkeypatch.setattr(store, "create_running", create)

    async def wait(self) -> None:
        assert await asyncio.to_thread(self.reached.wait, 10)


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", sorted(ERRORS))
async def test_a_refused_failure_write_is_repeated_until_the_row_ends(monkeypatch, kind):
    _seed("t")
    _fails_with(monkeypatch, RuntimeError("provider failed"))
    calls = _refuse(monkeypatch, "fail", ERRORS[kind]())

    await _start()
    record = await _join()

    assert (record.status, record.error, len(calls)) == ("failed", "provider failed", 4)
    await asyncio.sleep(0)
    assert "cp" not in fork_runtime.handles


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", sorted(ERRORS))
async def test_a_refused_cancel_write_is_repeated_until_the_row_ends(monkeypatch, kind):
    _seed("t")
    _fails_with(monkeypatch, asyncio.CancelledError())
    calls = _refuse(monkeypatch, "cancel", ERRORS[kind]())

    await _start()

    assert ((await _join()).status, len(calls)) == ("cancelled", 4)


@pytest.mark.asyncio
async def test_a_turn_that_joins_during_the_refusals_gets_the_ended_row(monkeypatch):
    _seed("t")
    _fails_with(monkeypatch, RuntimeError("provider failed"))
    held = threading.Event()
    real = store.fail

    def fail(*args, **kwargs):
        if not held.is_set():
            raise ERRORS["lock"]()
        return real(*args, **kwargs)

    monkeypatch.setattr(store, "fail", fail)
    await _start()
    active = await runtime.request_checkpoint(_checkpoint("t", "cp-2"), None)
    joined = asyncio.create_task(_join(active.id))
    await asyncio.sleep(0.05)
    assert (active.id, joined.done(), _status("cp")) == ("cp", False, "running")
    held.set()

    assert (await joined).status == "failed"


@pytest.mark.asyncio
async def test_provider_error_text_sqlite_cannot_encode_still_ends_the_row(monkeypatch):
    _seed("t")
    _fails_with(monkeypatch, RuntimeError("bad byte \udce2 in the output"))

    await _start()
    record = await _join()

    assert (record.status, record.error) == ("failed", "bad byte ? in the output")


@pytest.mark.asyncio
@pytest.mark.parametrize("after_commit", [False, True])
async def test_a_requester_cancelled_during_the_create_leaves_an_attempt_that_ends(
    monkeypatch, after_commit,
):
    _seed("t")
    _fails_with(monkeypatch, RuntimeError("provider failed"))
    create = _HeldCreate(monkeypatch, after_commit=after_commit)
    asker = asyncio.create_task(_start())
    await create.wait()
    asker.cancel()
    await asyncio.sleep(0.02)
    create.release.set()

    with pytest.raises(asyncio.CancelledError):
        await asker
    assert (await _join()).status == "failed"


@pytest.mark.asyncio
async def test_a_model_switch_survives_its_driver_being_cancelled_during_the_create(monkeypatch):
    """The driver can be a tool call of another chat; the switch's checkpoint is not that chat's."""
    from thread import model_checkpoint, model_pending
    from thread.model_state import ModelSwitchCheckpointRequired

    _seed("t")
    request = replace(CheckpointModelSwitchHarness._request(), thread_id="t")
    failures, called, finish = [], asyncio.Event(), asyncio.Event()

    async def commit(_request):
        raise ModelSwitchCheckpointRequired(request.source_model, request.destination_model)

    async def prepare(_request, checkpoint_id):
        row = replace(_checkpoint("t", checkpoint_id), trigger="model_switch")
        return CheckpointAdmission(row, _provider("t", checkpoint_id))

    async def fail(_request, error):
        failures.append(str(error))

    async def invoke(_request, _cancel):
        called.set()
        await finish.wait()
        raise RuntimeError("provider failed")

    monkeypatch.setattr("infra.model_switches.advance_pending_switch", lambda *_args: request)
    monkeypatch.setattr(model_pending, "_commit_fitting_switch", commit)
    monkeypatch.setattr(model_pending, "_fail_switch", fail)
    monkeypatch.setattr(model_checkpoint, "new_checkpoint_id", lambda: "cp")
    monkeypatch.setattr(model_checkpoint, "prepare_source_checkpoint", prepare)
    monkeypatch.setattr(model_checkpoint, "relevant_checkpoint", lambda _r: checkpoint_queries.read("cp"))
    monkeypatch.setattr(runtime, "_invoke", invoke)
    create = _HeldCreate(monkeypatch, after_commit=False)
    driver = asyncio.create_task(model_pending.drive_pending_model_switch("t"))
    await create.wait()
    driver.cancel()
    await asyncio.sleep(0.02)
    create.release.set()

    with pytest.raises(asyncio.CancelledError):
        await driver
    await asyncio.wait_for(called.wait(), 5)
    assert await model_pending.drive_pending_model_switch("t") is request
    assert (_status("cp"), failures) == ("running", [])
    monkeypatch.setattr(runtime, "_notify_completion", _no_wake)
    finish.set()
    await _join()


async def _no_wake(_record) -> None:
    """End an attempt without re-driving its thread."""


@pytest.mark.asyncio
@pytest.mark.parametrize("after_commit", [False, True])
@pytest.mark.parametrize("cancels_task, refusals", [(True, 0), (True, 2), (False, 0)])
async def test_stop_during_the_create_ends_the_checkpoint_its_turn_needs(
    monkeypatch, after_commit, cancels_task, refusals,
):
    """The row ends before the Turn does, so the next Turn cannot find it running.

    Claude Code's Stop also cancels the task at the boundary; the others only signal it.
    """
    _seed("t")
    _refuse(monkeypatch, "cancel", ERRORS["lock"](), times=refusals)
    told = []

    async def invoke(_request, cancel):
        await asyncio.wait_for(cancel.wait(), 10)
        told.append(None)
        raise asyncio.CancelledError

    monkeypatch.setattr(runtime, "_invoke", invoke)
    create, scope = _HeldCreate(monkeypatch, after_commit=after_commit), CheckpointWaitScope()
    turn = asyncio.create_task(_send_at_the_context_limit(_next_input(), scope))
    await create.wait()
    scope.request_stop()
    if cancels_task:
        turn.cancel()
    await asyncio.sleep(0.02)
    create.release.set()

    with pytest.raises(asyncio.CancelledError):
        await turn
    with get_db() as db:
        rows = [row[0] for row in db.execute("SELECT status FROM checkpoints")]
    assert rows == ["cancelled"]
    await asyncio.wait_for(asyncio.gather(*(handle.task for handle in fork_runtime.handles.values())), 5)
    await asyncio.sleep(0)
    assert fork_runtime.handles == {}
    assert not (cancels_task and told)


@pytest.mark.asyncio
async def test_a_requester_cancelled_during_a_refused_create_stays_cancelled(monkeypatch):
    _seed("t")
    create = _HeldCreate(monkeypatch, after_commit=False)
    asker = asyncio.create_task(runtime.request_checkpoint(
        replace(_checkpoint("t", "cp"), history_epoch=7), _provider("t", "cp")))
    await create.wait()
    asker.cancel()
    await asyncio.sleep(0.02)
    create.release.set()

    with pytest.raises(asyncio.CancelledError):
        await asker
    assert _status("cp") is None and not runtime._starting


@pytest.mark.asyncio
async def test_a_turn_that_reads_the_row_before_its_task_exists_waits_for_it(monkeypatch):
    """#1982: the row is committed and visible, and its task is not registered yet."""
    _seed("t")

    async def invoke(_request, _cancel):
        return ProviderForkResult("body", None)

    monkeypatch.setattr(runtime, "_invoke", invoke)
    create = _HeldCreate(monkeypatch, after_commit=True)
    first = asyncio.create_task(_start())
    await create.wait()
    active = await runtime.request_checkpoint(_checkpoint("t", "cp-2"), None)
    joined = asyncio.create_task(_join(active.id))
    await asyncio.sleep(0.05)
    assert (active.id, joined.done()) == ("cp", False)
    create.release.set()
    await first

    assert (await joined).status == "installed"


@pytest.mark.asyncio
async def test_a_cancel_before_the_task_exists_reaches_the_provider_call(monkeypatch):
    _seed("t")

    async def invoke(_request, cancel):
        await asyncio.wait_for(cancel.wait(), 10)
        raise asyncio.CancelledError

    monkeypatch.setattr(runtime, "_invoke", invoke)
    create = _HeldCreate(monkeypatch, after_commit=True)
    first = asyncio.create_task(_start())
    await create.wait()
    cancelling = asyncio.create_task(runtime.cancel_checkpoint("cp"))
    await asyncio.sleep(0.02)
    create.release.set()
    await first

    assert (await cancelling).status == "cancelled"
    assert (await _join()).status == "cancelled"


@pytest.mark.asyncio
async def test_a_cancel_request_answers_while_its_write_is_refused(monkeypatch):
    """Only the attempt repeats its end write: a request that did would hold up the server's stop."""
    from api import checkpoints as api

    _seed("t")
    with get_db() as db:
        user = db.execute("SELECT user_id FROM threads WHERE id='t'").fetchone()[0]

    async def signed_in(_token):
        return {"id": user}

    monkeypatch.setattr(api, "authenticate_async", signed_in)
    allowed_cancel = store.cancel
    _refuse(monkeypatch, "cancel", ERRORS["disk_full"](), times=float("inf"))
    called = asyncio.Event()

    async def invoke(_request, cancel):
        called.set()
        await cancel.wait()
        raise asyncio.CancelledError

    monkeypatch.setattr(runtime, "_invoke", invoke)
    await _start()
    await asyncio.wait_for(called.wait(), 5)

    with pytest.raises(sqlite3.OperationalError):
        await asyncio.wait_for(api.cancel_exact_checkpoint("t", "cp", token="t"), 5)

    assert _status("cp") == "running"
    monkeypatch.setattr(store, "cancel", allowed_cancel)
    assert (await _join()).status == "cancelled"


@pytest.mark.asyncio
@pytest.mark.parametrize("refusals", [0, 1, 5])
async def test_stop_while_waiting_ends_the_row_before_the_turn(monkeypatch, refusals):
    """Stop and the attempt both write the end; a refusal of either must not leave the row running."""
    _seed("t")
    _refuse(monkeypatch, "cancel", ERRORS["lock"](), times=refusals)
    called, scope = asyncio.Event(), CheckpointWaitScope()

    async def invoke(_request, cancel):
        called.set()
        await cancel.wait()
        raise asyncio.CancelledError

    monkeypatch.setattr(runtime, "_invoke", invoke)
    turn = asyncio.create_task(_send_at_the_context_limit(_next_input(), scope))
    await asyncio.wait_for(called.wait(), 10)
    while scope.checkpoint_id is None:
        await asyncio.sleep(0.01)
    scope.request_stop()

    with pytest.raises(asyncio.CancelledError):
        await turn
    with get_db() as db:
        rows = [row[0] for row in db.execute("SELECT status FROM checkpoints")]
    assert rows == ["cancelled"]
    await asyncio.gather(*(handle.task for handle in fork_runtime.handles.values()))


@pytest.mark.asyncio
async def test_shutdown_leaves_a_refused_end_for_startup_and_logs_it(monkeypatch, caplog):
    _seed("t")
    _fails_with(monkeypatch, RuntimeError("provider failed"))
    calls = _refuse(monkeypatch, "fail", ERRORS["lock"](), times=float("inf"))
    monkeypatch.setattr(app_loop, "_ENDING", asyncio.get_running_loop())
    monkeypatch.setattr(runtime, "shutting_down", lambda: False)
    caplog.set_level(logging.ERROR, logger="core.fork_runtime")

    await _start()
    with pytest.raises(sqlite3.OperationalError):
        await _join()
    await asyncio.sleep(0)

    assert (len(calls), _status("cp")) == (1, "running")
    assert "fork cp ended with an exception" in caplog.text
    ended = await runtime.reconcile_startup_checkpoints()
    assert [(row.id, row.status) for row in ended] == [("cp", "failed")]


@pytest.mark.asyncio
async def test_shutdown_does_not_wait_out_a_retry_delay(monkeypatch):
    """The service manager may kill the app before the later owners stop."""
    _seed("t")
    _fails_with(monkeypatch, RuntimeError("provider failed"))
    monkeypatch.setattr(lock_retry, "FIRST_DELAY_S", 30.0)
    calls = _refuse(monkeypatch, "fail", ERRORS["lock"](), times=1)
    await _start()
    while not calls:
        await asyncio.sleep(0.01)
    await asyncio.sleep(0.05)

    began = time.monotonic()
    monkeypatch.setattr(app_loop, "_ENDING", asyncio.get_running_loop())
    await shutdown_fork_owners()

    assert time.monotonic() - began < 5
    assert (_status("cp"), fork_runtime.handles) == ("cancelled", {})


@pytest.mark.asyncio
async def test_no_attempt_starts_once_shutdown_has_begun(monkeypatch):
    _seed("t")
    launched = []
    monkeypatch.setattr(runtime, "_launch_checkpoint", lambda *args: launched.append(args))
    monkeypatch.setattr(app_loop, "_ENDING", asyncio.get_running_loop())

    await _start()

    assert (launched, _status("cp")) == ([], "running")


def _next_input(metadata=None):
    batch = admit_input(
        "t", role="user", content="next", intent="apply_now", message_id="next-input",
        turn_id="next-turn", boot_epoch="boot", admitted_at="t2", metadata=metadata,
    ).batch
    assert batch is not None
    return batch


async def _send_at_the_context_limit(batch, scope=None):
    """Drive ``batch`` to a provider call that must have a checkpoint first."""
    async def prepare(checkpoint_id, _required):
        request = replace(_checkpoint("t", checkpoint_id), originating_turn_id="next-turn")
        return CheckpointAdmission(request, _provider("t", checkpoint_id))

    async def render(_record):
        return InstalledContinuation(1_000, None)

    async def dispatch(evidence):
        continuation = await maintain_before_provider_call(ProviderBoundary(
            thread_id="t", turn=batch.identity, context_window=100_000,
            canonical_input_tokens=100_001, provider_input_tokens=100_001,
            minimum_input_tokens=1_000, adopted_checkpoint_id=None,
            active_checkpoint=checkpoint_queries.active_for_thread("t"),
            installed_checkpoint=None, prepare_checkpoint=prepare,
            render_installed=render, wait_scope=scope or CheckpointWaitScope(),
        ))
        evidence.mark_accepted()
        return continuation

    return await asyncio.wait_for(
        dispatch_fenced_batch(batch, dispatch, attempt_id="attempt", started_at="t3"), 10)


@pytest.mark.asyncio
@pytest.mark.parametrize("sender", ["person", "agent"])
async def test_the_thread_takes_the_next_input_after_a_refused_end(monkeypatch, sender):
    """The reported wedge: every later turn and send joined a row nothing would end."""
    _seed("t")
    _fails_with(monkeypatch, RuntimeError("provider failed"))
    _refuse(monkeypatch, "fail", ERRORS["lock"]())
    await _start()
    await asyncio.wait({fork_runtime.handles["cp"].task}, timeout=10)

    async def invoke(_request, _cancel):
        return ProviderForkResult("body", None)

    monkeypatch.setattr(runtime, "_invoke", invoke)
    continuation = await _send_at_the_context_limit(_next_input(
        {"sender_kind": "agent", "from_thread": "peer"} if sender == "agent" else None))

    assert continuation.checkpoint_id != "cp" and _status(continuation.checkpoint_id) == "installed"
    assert _status("cp") == "failed"


@pytest.mark.asyncio
@pytest.mark.parametrize("meets", ["while_waiting", "with_its_end_refused", "after_the_join"])
async def test_shutdown_keeps_the_input_of_a_turn_that_needs_a_checkpoint(monkeypatch, meets):
    """The next startup sends it, as it does for any Turn shutdown cancels (#4406)."""
    _seed("t")

    async def invoke(_request, cancel):
        await cancel.wait()
        raise asyncio.CancelledError

    monkeypatch.setattr(runtime, "_invoke", invoke)
    batch = _next_input()

    async def shut_down():
        monkeypatch.setattr(app_loop, "_ENDING", asyncio.get_running_loop())
        await shutdown_fork_owners()

    if meets == "after_the_join":
        await shut_down()
        turn = asyncio.create_task(_send_at_the_context_limit(batch))
    else:
        turn = asyncio.create_task(_send_at_the_context_limit(batch))
        while not fork_runtime.handles:
            await asyncio.sleep(0.01)
        await asyncio.sleep(0.05)
        if meets == "with_its_end_refused":
            _refuse(monkeypatch, "cancel", ERRORS["lock"](), times=float("inf"))
            with pytest.raises(sqlite3.OperationalError):
                await shut_down()
        else:
            await shut_down()

    with pytest.raises(asyncio.CancelledError):
        await turn
    settled = await commit_turn_terminal("next-turn", "cancelled")
    with get_db() as db:
        state = db.execute("SELECT delivery_state FROM messages WHERE id='next-input'").fetchone()[0]
    assert (settled.result, state) == (TerminalResult.LEFT_RUNNING, "queued")
