"""A finished background command's private sandbox profile is deleted off the event loop.

By thread identity and events: no sleep as an assertion and no millisecond budget. The 30 s waits
are hang guards only.
"""

from __future__ import annotations

import asyncio
import os
import sys
import threading
from pathlib import Path

import pytest

HANG_GUARD_SECONDS = 30
SLEEPS = "import time;time.sleep(30)"
EXITS = "print('done')"


async def _guard(awaitable):
    return await asyncio.wait_for(awaitable, HANG_GUARD_SECONDS)


class _Deletes:
    """Records each delete of the watched paths, and can hold one open or refuse one."""

    def __init__(self, monkeypatch, *paths: Path) -> None:
        self.loop = asyncio.get_running_loop()
        self.loop_thread = threading.get_ident()
        self.calls: list[Path] = []
        self.on_loop: list[bool] = []
        self.refused: set[Path] = set()
        self.started = asyncio.Event()
        self.release = threading.Event()
        self.release.set()
        real_unlink = Path.unlink

        def unlink(path, *args, **kwargs):
            if path not in paths:
                return real_unlink(path, *args, **kwargs)
            on_loop = threading.get_ident() == self.loop_thread
            self.calls.append(path)
            self.on_loop.append(on_loop)
            self.loop.call_soon_threadsafe(self.started.set)
            if not on_loop:  # holding the loop thread would hang the test instead of failing it
                assert self.release.wait(HANG_GUARD_SECONDS), "the held delete was never released"
            if path in self.refused:
                raise PermissionError("this path cannot be removed")
            return real_unlink(path, *args, **kwargs)

        monkeypatch.setattr(Path, "unlink", unlink)

    def hold(self) -> None:
        self.release.clear()


def _profile(tmp_path: Path, name: str) -> Path:
    path = tmp_path.resolve() / name
    path.write_text("(version 1)\n", encoding="utf-8")
    return path


@pytest.fixture
async def owner(tmp_path):
    from host_access.processes import ProcessCleanupError, ProcessOwner

    notices: list[tuple[str, str]] = []

    async def record_transition(record, kind) -> None:
        notices.append((record.handle, kind))

    process_owner = ProcessOwner(
        runtime_dir=tmp_path / "runtime", term_grace_seconds=0.1, kill_grace_seconds=1.0,
    )
    process_owner.configure_transition_callback(record_transition)
    process_owner.notices = notices
    yield process_owner
    try:
        await process_owner.shutdown()
    except ProcessCleanupError:
        # Tests that refuse a delete on purpose leave that failure retained.
        assert process_owner.live_count() == 0


async def _spawn(owner, script: str, *cleanup_paths: Path):
    started = await owner.spawn(
        [sys.executable, "-c", script],
        thread_id="thread-a", turn_id="turn-a", cwd=Path.cwd(), env=os.environ,
        timeout_seconds=HANG_GUARD_SECONDS, background=True, cleanup_paths=cleanup_paths,
    )
    return owner._runtimes[started.handle]


def _announce_terminations(owner, monkeypatch) -> asyncio.Queue:
    """Report each termination as it begins; its next step is the wait for ``cleanup_lock``."""
    entered: asyncio.Queue = asyncio.Queue()
    real_terminate = owner._terminate_runtime

    async def terminate(runtime, *, reason):
        entered.put_nowait(reason)
        return await real_terminate(runtime, reason=reason)

    monkeypatch.setattr(owner, "_terminate_runtime", terminate)
    return entered


def _finish_in_one_step(coroutine):
    """Run a coroutine that must not suspend, and return its result."""
    try:
        coroutine.send(None)
    except StopIteration as finished:
        return finished.value
    coroutine.close()
    raise AssertionError("the state change suspended although it had nothing to delete")


async def test_profile_delete_runs_off_the_event_loop_thread(owner, monkeypatch, tmp_path) -> None:
    profile = _profile(tmp_path, "profile.sb")
    deletes = _Deletes(monkeypatch, profile)

    runtime = await _spawn(owner, EXITS, profile)
    await _guard(runtime.watcher_task)

    assert runtime.record.terminal_state == "exited"
    assert deletes.calls == [profile]
    assert deletes.on_loop == [False]
    assert runtime.cleanup_paths == ()
    assert not profile.exists()


async def test_thread_close_waits_for_a_delete_in_progress(owner, monkeypatch, tmp_path) -> None:
    profile = _profile(tmp_path, "profile.sb")
    deletes = _Deletes(monkeypatch, profile)
    deletes.hold()
    entered = _announce_terminations(owner, monkeypatch)
    runtime = await _spawn(owner, EXITS, profile)
    close = None
    try:
        await _guard(deletes.started.wait())
        close = asyncio.create_task(owner.prepare_thread_close(["thread-a"]))
        assert await _guard(entered.get()) == "thread_deleted"

        # The command has ended, its profile has not gone yet, and close is behind the lock.
        assert runtime.record.terminal_state == "exited"
        assert runtime.cleanup_paths == (profile,)
        assert profile.exists()
        assert runtime.cleanup_lock.locked()
        assert not close.done()
    finally:
        deletes.release.set()

    token = await _guard(close)

    assert token.handles == (runtime.record.handle,)
    assert not profile.exists()
    assert runtime.cleanup_paths == ()
    assert deletes.calls == [profile]


async def test_cancel_during_the_delete_keeps_the_path_that_was_not_removed(
    owner, monkeypatch, tmp_path,
) -> None:
    from host_access.processes import ProcessCleanupError

    removable, stuck = _profile(tmp_path, "removable.sb"), _profile(tmp_path, "stuck.sb")
    deletes = _Deletes(monkeypatch, removable, stuck)
    deletes.refused.add(stuck)
    deletes.hold()
    runtime = await _spawn(owner, EXITS, removable, stuck)
    try:
        await _guard(deletes.started.wait())
        runtime.watcher_task.cancel()
        assert runtime.cleanup_paths == (removable, stuck)  # never emptied before the job ends
    finally:
        deletes.release.set()
    with pytest.raises(asyncio.CancelledError):
        await _guard(runtime.watcher_task)

    assert not removable.exists()
    assert stuck.exists()
    assert runtime.cleanup_paths == (stuck,)
    assert owner._failures == []  # the kept path is the only record of the failed delete

    with pytest.raises(ProcessCleanupError, match="retained 1 cleanup path"):
        await _guard(owner.prepare_thread_close(["thread-a"]))
    assert runtime.cleanup_paths == (stuck,)

    deletes.refused.clear()
    await _guard(owner.prepare_thread_close(["thread-a"]))
    assert runtime.cleanup_paths == ()
    assert not stuck.exists()
    assert deletes.calls == [removable, stuck, stuck, stuck]


async def test_death_unverified_deletes_nothing(owner, monkeypatch, tmp_path) -> None:
    profile = _profile(tmp_path, "profile.sb")
    deletes = _Deletes(monkeypatch, profile)
    real_set_state = owner._set_state
    states: list[str] = []

    async def set_state(runtime, terminal_state):
        states.append(terminal_state)
        if terminal_state == "death_unverified":
            return _finish_in_one_step(real_set_state(runtime, terminal_state))
        return await real_set_state(runtime, terminal_state)

    async def fail_to_watch(_runtime) -> None:
        raise RuntimeError("the watcher could not follow the process")

    monkeypatch.setattr(owner, "_set_state", set_state)
    monkeypatch.setattr(owner, "_await_background_exit", fail_to_watch)
    runtime = await _spawn(owner, SLEEPS, profile)
    await _guard(runtime.watcher_task)

    assert states == ["death_unverified"]
    assert runtime.record.terminal_state == "death_unverified"
    assert deletes.calls == []
    assert profile.exists()
    assert runtime.cleanup_paths == (profile,)

    # Once the death is confirmed the same path is deleted.
    await _guard(owner.stop(runtime.record.handle, thread_id="thread-a"))
    assert deletes.calls == [profile]
    assert not profile.exists()


async def test_two_terminations_at_once_end_in_one_state(owner, monkeypatch, tmp_path) -> None:
    profile = _profile(tmp_path, "profile.sb")
    deletes = _Deletes(monkeypatch, profile)
    deletes.hold()
    entered = _announce_terminations(owner, monkeypatch)
    runtime = await _spawn(owner, SLEEPS, profile)
    handle = runtime.record.handle
    try:
        first = asyncio.create_task(owner.stop(handle, thread_id="thread-a"))
        await _guard(deletes.started.wait())
        second = asyncio.create_task(owner.stop(handle, thread_id="thread-a"))
        for _ in range(2):
            assert await _guard(entered.get()) == "managed_stop"
        settled = runtime.record

        assert settled.terminal_state in {"terminated", "killed"}
        assert runtime.cleanup_lock.locked()
        assert not first.done()
        assert not second.done()
    finally:
        deletes.release.set()

    assert await _guard(asyncio.gather(first, second)) == [settled, settled]
    await _guard(runtime.watcher_task)
    await _guard(owner.drain_transitions())
    assert runtime.record == settled
    assert deletes.calls == [profile]
    assert not profile.exists()
    assert owner.notices.count((handle, "terminal")) == 1


async def test_foreground_run_without_cleanup_paths_never_uses_the_worker(owner, monkeypatch) -> None:
    from host_access import processes

    real_set_state, real_run_off_db = owner._set_state, processes.run_off_db
    states: list[str] = []
    jobs: list[str] = []

    async def set_state(runtime, terminal_state):
        states.append(terminal_state)
        before = len(jobs)
        record = _finish_in_one_step(real_set_state(runtime, terminal_state))
        assert jobs[before:] == []
        return record

    async def run_off_db(fn, *args, **kwargs):
        jobs.append(fn.__name__)
        return await real_run_off_db(fn, *args, **kwargs)

    monkeypatch.setattr(owner, "_set_state", set_state)
    monkeypatch.setattr(processes, "run_off_db", run_off_db)

    result = await _guard(owner.spawn(
        [sys.executable, "-c", EXITS],
        thread_id="thread-a", turn_id="turn-a", cwd=Path.cwd(), env=os.environ,
        timeout_seconds=HANG_GUARD_SECONDS, background=False,
    ))

    assert result.stdout == b"done\n"
    assert result.record.terminal_state == "exited"
    assert states == ["exited"]
