"""The background-task keeper's shutdown drain: cancel, join, repeat, no reraise."""

import asyncio

import pytest

from infra.background_tasks import background_tasks, drain, remaining, track_background_task


@pytest.fixture
async def drained():
    """Drain whatever this test tracked, so the process keeper is left as found."""
    yield
    for task in tuple(background_tasks):
        if not task.done():
            task.cancel()
    await drain()


@pytest.mark.asyncio
async def test_drain_cancels_and_joins_a_running_tracked_task(drained) -> None:
    stopped = asyncio.Event()

    async def running() -> None:
        try:
            await asyncio.Event().wait()
        finally:
            stopped.set()

    task = asyncio.create_task(running())
    track_background_task(task)
    await asyncio.sleep(0)  # let the task reach its first real await
    await drain()
    assert task.cancelled()
    assert stopped.is_set()
    assert remaining() == 0


@pytest.mark.asyncio
async def test_drain_repeats_to_catch_a_task_started_during_a_pass(drained) -> None:
    child: asyncio.Task | None = None

    async def grandchild() -> None:
        await asyncio.Event().wait()

    async def parent() -> None:
        nonlocal child
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            # Entered the set while the drain's first pass was joining: only a
            # repeat drain finds it. Without the repeat, remaining() stays 1.
            child = asyncio.create_task(grandchild())
            track_background_task(child)
            raise

    task = asyncio.create_task(parent())
    track_background_task(task)
    await asyncio.sleep(0)  # let the parent reach its first real await
    await drain()
    assert child is not None
    assert child.cancelled()
    assert remaining() == 0


@pytest.mark.asyncio
async def test_drain_does_not_reraise_a_task_that_already_failed(drained) -> None:
    async def failing() -> None:
        raise RuntimeError("already logged by the observer")

    failed = asyncio.create_task(failing())
    track_background_task(failed)
    with pytest.raises(RuntimeError):
        await failed
    await asyncio.sleep(0)  # the observer discards and logs it

    async def running() -> None:
        await asyncio.Event().wait()

    runner = asyncio.create_task(running())
    track_background_task(runner)
    await drain()  # must not raise for the task that failed before the drain
    assert runner.cancelled()
    assert remaining() == 0


@pytest.mark.asyncio
async def test_drain_ends_the_login_check_a_shielded_waiter_awaits(drained, monkeypatch) -> None:
    from connections import harness_usage_check as checks

    async def control_read(provider: str, account_id: str) -> None:
        await asyncio.Event().wait()

    monkeypatch.setattr(checks, "_CHECKS", {})
    monkeypatch.setattr(checks, "_check", control_read)
    read = checks._login_check_task("claude", "account-1")
    await asyncio.sleep(0)
    assert read in background_tasks
    await drain()
    assert read.cancelled()
    assert remaining() == 0
