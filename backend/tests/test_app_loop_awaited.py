"""Real two-loop completion and cancellation, without a DB-worker callback."""
import asyncio
import inspect
import threading
from typing import Any

import pytest
from loguru import logger

from infra import app_loop
from infra.db_async import run_in_db


def _record_handoff_cancel(monkeypatch) -> dict:
    """Record what each ``_Handoff.cancel()`` actually did, watched from outside ``app_loop``.

    The cancelled-drain test below failed at its ``await caller`` with DID NOT RAISE,
    fifteen lines after the cancel was sent, with nothing recording which branch ran or
    whether the owner task was still running. This records both facts by wrapping the
    real method and letting it do the work, so a recurrence names its cause instead of
    reporting it late.
    """
    recorded: dict[str, Any] = {'calls': [], 'task_done_when_cancel_applied': None}
    original = app_loop._Handoff.cancel

    def cancel(self):
        # The three conditions cancel() itself checks first, read before it runs.
        settled, already_sent, no_task = self.result.done(), self.cancel_sent, self.task is None
        original(self)
        if settled:
            branch = 'returned without sending: this receipt was already settled'
        elif already_sent:
            branch = 'returned without sending: a cancel was already sent'
        elif no_task:
            branch = 'returned without sending: no task had started, coroutine closed'
        else:
            try:
                current = asyncio.get_running_loop()
            except RuntimeError:
                current = None
            branch = ('cancelled its own task directly' if current is self.loop
                      else 'queued task.cancel onto the owner loop')
            if current is self.loop:
                recorded['task_done_when_cancel_applied'] = self.task.done()
            else:
                # Queued behind the task.cancel the real method just queued; the owner
                # loop's ready queue is FIFO, so this runs right after it is applied.
                self.loop.call_soon_threadsafe(
                    lambda: recorded.__setitem__('task_done_when_cancel_applied', self.task.done()))
        recorded['calls'].append({'branch': branch, 'sent': not (settled or already_sent or no_task)})

    monkeypatch.setattr(app_loop._Handoff, 'cancel', cancel)
    return recorded


@pytest.fixture
async def owner():
    ready = threading.Event()
    loop = asyncio.new_event_loop()
    def run():
        asyncio.set_event_loop(loop)
        app_loop.capture(loop)
        ready.set()
        loop.run_forever()
        loop.close()
    thread = threading.Thread(target=run)
    thread.start()
    await asyncio.to_thread(ready.wait)
    yield loop
    app_loop.clear()
    drained = asyncio.run_coroutine_threadsafe(app_loop.drain_awaited(), loop)
    await asyncio.wrap_future(drained)
    loop.call_soon_threadsafe(loop.stop)
    await asyncio.to_thread(thread.join)
    assert app_loop.awaited_count() == 0


@pytest.mark.asyncio
async def test_result_runs_on_actual_owner_and_db_worker(owner):
    caller = asyncio.get_running_loop()
    async def work():
        actual = asyncio.get_running_loop()
        worker = await run_in_db(threading.get_ident)
        return actual, threading.get_ident(), worker
    actual, owner_thread, worker_thread = await app_loop.await_on_owner(work(), owner=owner)
    assert actual is owner and actual is not caller
    assert owner_thread != threading.get_ident() and worker_thread != owner_thread


@pytest.mark.asyncio
async def test_missing_mismatched_and_closed_owner_close_coroutine(owner):
    async def work():
        pytest.fail('unavailable owner ran work')
    for target in (None, asyncio.get_running_loop()):
        coro = work()
        with pytest.raises(app_loop.AppLoopUnavailable):
            await app_loop.await_on_owner(coro, owner=target)
        assert inspect.getcoroutinestate(coro) == inspect.CORO_CLOSED
    closed = asyncio.new_event_loop()
    closed.close()
    coro = work()
    with pytest.raises(app_loop.AppLoopUnavailable):
        await app_loop.await_on_owner(coro, owner=closed)
    assert inspect.getcoroutinestate(coro) == inspect.CORO_CLOSED


@pytest.mark.asyncio
async def test_repeated_started_cancellation_joins_actual_db_worker(owner):
    entered, release = threading.Event(), threading.Event()
    finished = []
    def database_work():
        entered.set()
        assert release.wait(5)
        finished.append('committed')
    async def work():
        try:
            await run_in_db(database_work)
        finally:
            finished.append('owner_done')
    task = asyncio.create_task(app_loop.await_on_owner(work(), owner=owner))
    assert await asyncio.to_thread(entered.wait, 5)
    task.cancel()
    await asyncio.sleep(0)
    task.cancel()
    await asyncio.sleep(0)
    assert not task.done() and app_loop.awaited_count() == 1
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert finished == ['committed', 'owner_done']
    assert app_loop.awaited_count() == 0


@pytest.mark.asyncio
async def test_clear_refuses_queued_work_and_settles_before_callback(owner):
    blocked, release = threading.Event(), threading.Event()
    def block():
        blocked.set()
        assert release.wait(5)
    owner.call_soon_threadsafe(block)
    assert await asyncio.to_thread(blocked.wait, 5)
    ran = []
    async def work():
        ran.append(True)
    coro = work()
    task = asyncio.create_task(app_loop.await_on_owner(coro, owner=owner))
    await asyncio.sleep(0)
    assert app_loop.awaited_count() == 1
    app_loop.clear()
    with pytest.raises(app_loop.AppLoopUnavailable):
        await task
    release.set()
    assert ran == [] and inspect.getcoroutinestate(coro) == inspect.CORO_CLOSED


@pytest.mark.asyncio
async def test_queued_cancel_never_starts(owner):
    blocked, release = threading.Event(), threading.Event()
    def block():
        blocked.set()
        assert release.wait(5)
    owner.call_soon_threadsafe(block)
    assert await asyncio.to_thread(blocked.wait, 5)
    ran = []
    async def work():
        ran.append(True)
    task = asyncio.create_task(app_loop.await_on_owner(work(), owner=owner))
    await asyncio.sleep(0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    release.set()
    assert ran == [] and app_loop.awaited_count() == 0


@pytest.mark.asyncio
@pytest.mark.parametrize('wrapped', [False, True])
async def test_cancelled_drain_keeps_receipt_until_actual_two_loop_db_completion(owner, wrapped, monkeypatch):
    from app_shutdown_join import join_cleanup_owner

    entered, release = threading.Event(), threading.Event()
    finished = []
    def database_work():
        entered.set()
        assert release.wait(5)
        finished.append('database_done')
    async def work():
        try:
            await run_in_db(database_work)
        finally:
            finished.append('owner_done')
    caller = asyncio.create_task(app_loop.await_on_owner(work(), owner=owner))
    assert await asyncio.to_thread(entered.wait, 5)
    # The job can start before the owner task is waiting on it. A job that ends first hands its
    # result over at once (Python 3.13+), and the cancel would find the task finished. The owner
    # loop runs this only after the task has suspended on the job.
    await asyncio.wrap_future(asyncio.run_coroutine_threadsafe(asyncio.sleep(0), owner))
    receipt = next(iter(app_loop._AWAITED))
    recorded = _record_handoff_cancel(monkeypatch)
    app_loop.clear()
    awaitable = app_loop.drain_awaited()
    drain = asyncio.create_task(join_cleanup_owner(awaitable) if wrapped else awaitable)
    try:
        await asyncio.sleep(0)
        drain.cancel()
        await asyncio.sleep(0)
        drain.cancel()
        await asyncio.sleep(0)
        assert not receipt.result.done(), 'cleanup cancellation settled the completion receipt'
        assert not caller.done() and not drain.done()
        assert app_loop.awaited_count() == 1
        release.set()
        if wrapped:
            result, cancellation = await drain
            assert result is None and isinstance(cancellation, asyncio.CancelledError)
        else:
            with pytest.raises(asyncio.CancelledError):
                await drain
        # This test only means anything if the drain's cancel reached a task that was
        # still running. Without this, a lost cancel shows up 15 lines below as a bare
        # DID NOT RAISE, with no record of which branch ran.
        branches = [call['branch'] for call in recorded['calls']]
        assert any(call['sent'] for call in recorded['calls']), (
            'no cancel reached the owner task: ' + (
                'drain_awaited never called _Handoff.cancel' if not recorded['calls']
                else f'_Handoff.cancel was called {len(recorded["calls"])}x, each returning early: {branches}'))
        assert recorded['task_done_when_cancel_applied'] is False, (
            'the owner task had already finished when the cancel arrived, so task.cancel '
            'landed on a finished task and this caller returns a result instead of raising; '
            f'branches: {branches}')
        with pytest.raises(asyncio.CancelledError):
            await caller
        assert finished == ['database_done', 'owner_done']
        assert receipt.result.done() and not receipt.result.cancelled()
        assert app_loop.awaited_count() == 0
    finally:
        release.set()
        await asyncio.gather(caller, drain, return_exceptions=True)


@pytest.mark.asyncio
async def test_same_loop_result_uses_same_joined_contract():
    loop = asyncio.get_running_loop()
    app_loop.capture(loop)
    async def work():
        return asyncio.get_running_loop()
    assert await app_loop.await_on_owner(work(), owner=loop) is loop
    assert app_loop.awaited_count() == 0
    app_loop.clear()


@pytest.mark.asyncio
async def test_failure_reaches_only_the_awaiting_caller_not_the_detached_work_log(owner):
    """The caller gets the exception; the detached-work observer must not log it a second time at ERROR."""
    logged: list[str] = []
    sink = logger.add(lambda message: logged.append(str(message)), level="ERROR")

    async def refuse():
        raise ValueError("refused for the caller")

    try:
        with pytest.raises(ValueError, match="refused for the caller"):
            await app_loop.await_on_owner(refuse(), owner=owner)
        # Let the owner loop run the task's done callbacks.
        await asyncio.wrap_future(asyncio.run_coroutine_threadsafe(asyncio.sleep(0), owner))
    finally:
        logger.remove(sink)
    assert logged == []


@pytest.mark.asyncio
async def test_failure_after_the_caller_is_cancelled_is_logged_once(owner):
    """A cancelled caller raises its cancellation, not the task's failure, so it logs that failure once at ERROR."""
    logged: list[str] = []
    sink = logger.add(lambda message: logged.append(str(message)), level="ERROR")
    entered = threading.Event()

    async def work():
        entered.set()
        try:
            await asyncio.sleep(5)
        finally:
            raise ValueError("rollback failed while cancelling")

    try:
        task = asyncio.create_task(app_loop.await_on_owner(work(), owner=owner))
        assert await asyncio.to_thread(entered.wait, 5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    finally:
        logger.remove(sink)
    assert len(logged) == 1 and "rollback failed while cancelling" in logged[0]
    assert app_loop.awaited_count() == 0


@pytest.mark.asyncio
async def test_failure_finished_before_the_caller_is_cancelled_is_logged_once(owner):
    """The task fails first and the caller is cancelled before it resumes: no cancel is sent, yet the failure is logged."""
    logged: list[str] = []
    sink = logger.add(lambda message: logged.append(str(message)), level="ERROR")
    entered = threading.Event()
    release = threading.Event()

    async def work():
        entered.set()
        await asyncio.to_thread(release.wait, 5)
        raise ValueError("failed before the cancel")

    try:
        task = asyncio.create_task(app_loop.await_on_owner(work(), owner=owner))
        assert await asyncio.to_thread(entered.wait, 5)
        (receipt,) = tuple(app_loop._AWAITED)
        release.set()
        # Block this loop until the owner settles the receipt, so the cancel lands before the caller resumes.
        assert isinstance(receipt.result.exception(timeout=5), ValueError)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    finally:
        logger.remove(sink)
    assert receipt.cancel_sent is False
    assert len(logged) == 1 and "failed before the cancel" in logged[0]


@pytest.mark.asyncio
async def test_drain_hands_a_waiting_callers_failure_to_that_caller_only(owner):
    """The drain cancels the task; a caller still waiting receives its failure, and nothing logs it at ERROR here."""
    logged: list[str] = []
    sink = logger.add(lambda message: logged.append(str(message)), level="ERROR")
    entered = threading.Event()

    async def work():
        entered.set()
        try:
            await asyncio.sleep(5)
        finally:
            raise ValueError("rollback failed during drain")

    try:
        caller = asyncio.create_task(app_loop.await_on_owner(work(), owner=owner))
        assert await asyncio.to_thread(entered.wait, 5)
        await asyncio.wrap_future(asyncio.run_coroutine_threadsafe(app_loop.drain_awaited(), owner))
        with pytest.raises(ValueError, match="rollback failed during drain"):
            await caller
    finally:
        logger.remove(sink)
    assert logged == []
