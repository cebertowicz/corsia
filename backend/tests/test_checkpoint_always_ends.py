"""#1983, #1982: a checkpoint row never stays running without a task that will end it."""

from __future__ import annotations

import asyncio
import logging
import sqlite3
import threading
from dataclasses import replace

import pytest

from core import checkpoint_runtime as runtime
from core import fork_runtime
from core.fork_types import ProviderForkResult
from infra import app_loop, checkpoint_queries, lock_retry
from infra import checkpoints as store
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
async def test_no_attempt_starts_once_shutdown_has_begun(monkeypatch):
    _seed("t")
    launched = []
    monkeypatch.setattr(runtime, "_launch_checkpoint", lambda *args: launched.append(args))
    monkeypatch.setattr(app_loop, "_ENDING", asyncio.get_running_loop())

    await _start()

    assert (launched, _status("cp")) == ([], "running")
