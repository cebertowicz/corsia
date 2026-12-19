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


@pytest.mark.asyncio
async def test_a_stop_receipt_failure_is_logged_by_the_keeper(drained, monkeypatch) -> None:
    import infra.background_tasks as keeper
    import ws

    logged: list[str] = []

    class _Logger:
        def opt(self, **_kwargs):
            return self

        def error(self, message, *args) -> None:
            logged.append(message.format(*args))

    async def failing_receipt(_ws, _sid, action, _turn_id) -> None:
        action.close()
        raise RuntimeError("receipt send failed")

    monkeypatch.setattr(keeper, "logger", _Logger())
    monkeypatch.setattr(ws, "_send_stop_receipt", failing_receipt)
    ws._handle_stop({}, "thread-1", None)
    await asyncio.sleep(0)  # the receipt task runs and fails
    await asyncio.sleep(0)  # its done callbacks run
    assert any("failing_receipt" in line for line in logged)


async def _run_retire_after_stop(monkeypatch, *, cancel: bool) -> list[object]:
    from ws import stop_runtime

    driven: list[object] = []
    retiring = asyncio.Event()

    async def retire_owners(*_args) -> bool:
        retiring.set()
        await asyncio.Event().wait()
        return True

    async def broadcast_rows(*_args) -> None:
        return None

    async def drive(settlement) -> None:
        driven.append(settlement)

    monkeypatch.setattr(stop_runtime, "_retire_stop_owners", retire_owners)
    monkeypatch.setattr(stop_runtime, "_abandon_stop_owners", lambda *_args: None)
    monkeypatch.setattr("infra.send_broadcast.broadcast_message_rows", broadcast_rows)
    monkeypatch.setattr("core.turn_core.drive_turn_settlement", drive)
    loop = asyncio.get_running_loop()
    deadline = loop.time() + (60.0 if cancel else 0.0)
    task = asyncio.create_task(stop_runtime.retire_after_stop(
        "thread-1", "turn-1", None, "settlement", (), deadline, None,
    ))
    track_background_task(task)
    if cancel:
        await retiring.wait()
        await drain()
        assert task.cancelled()
    else:
        await task
    return driven


@pytest.mark.asyncio
async def test_drain_cancelling_a_stop_settlement_starts_no_successor(drained, monkeypatch) -> None:
    assert await _run_retire_after_stop(monkeypatch, cancel=True) == []


@pytest.mark.asyncio
async def test_an_expired_stop_deadline_still_drives_the_successor(drained, monkeypatch) -> None:
    assert await _run_retire_after_stop(monkeypatch, cancel=False) == ["settlement"]
