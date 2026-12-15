"""A close that can't be confirmed is cleaned up by the browser owner itself: no block and no notice to the person."""
from __future__ import annotations

import asyncio
import dataclasses
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from host_access import browser_sessions as sessions
from host_access.processes import ProcessCleanupError, ProcessOwner
from tests.browser_process_fixture import EXIT_TIMEOUT, synthetic_browser  # noqa: F401


@pytest.mark.asyncio
async def test_process_shutdown_recovers_after_late_browser_ack(synthetic_browser, tmp_path):
    fake = synthetic_browser
    fake.env_changes['TEST_CLOSE_DELAY'] = '0.2'
    fake.owner.close_timeout = 0.01
    owner = ProcessOwner(runtime_dir=tmp_path, browser_owner=fake.owner)
    await fake.owner.run('thread', ['snapshot'])
    with pytest.raises(ProcessCleanupError):
        await owner.shutdown()
    runtime = fake.owner._sessions['thread']
    assert runtime.close_task is not None
    await runtime.close_task
    fake.owner.close_timeout = EXIT_TIMEOUT
    await fake.owner.close_thread('thread')
    assert owner.live_count() == 0
    await owner.shutdown()


@pytest.mark.asyncio
async def test_lease_pending_failure_is_not_retained_after_verified_close(synthetic_browser, tmp_path):
    fake = synthetic_browser
    fake.env_changes['TEST_CLOSE_DELAY'] = '0.2'
    fake.owner.close_timeout = 0.01
    owner = ProcessOwner(runtime_dir=tmp_path, browser_owner=fake.owner)
    await fake.owner.run('thread', ['snapshot'], lease_id='lease')
    with pytest.raises(sessions.BrowserSessionCleanupError) as caught:
        await owner.terminate_lease('lease')
    assert caught.value.recovery == 'pending'
    await fake.owner._sessions['thread'].close_task  # Verified close: the producer acknowledged.
    fake.owner.close_timeout = EXIT_TIMEOUT
    assert await fake.owner.close_thread('thread') == 'Browser session closed.'
    assert owner.live_count() == 0 and not owner._failures
    await owner.shutdown()


def test_unverified_guidance_never_asks_for_a_restart():
    tool = sessions.BrowserSessionCleanupError('x').tool_message
    assert 'restart CORSIA' not in tool and 'inform the user' not in tool
    assert 'Run the browser command again' in tool


@pytest.mark.asyncio
async def test_pending_close_is_typed_and_stays_owned(synthetic_browser):
    fake = synthetic_browser
    fake.env_changes['TEST_CLOSE_DELAY'] = '0.2'
    fake.owner.close_timeout = 0.01
    await fake.owner.run('thread', ['snapshot'])
    with pytest.raises(sessions.BrowserSessionCleanupError) as caught:
        await fake.owner.close_thread('thread')
    assert caught.value.recovery == 'pending'
    runtime = fake.owner._sessions['thread']
    assert runtime.close_task is not None
    await runtime.close_task
    fake.owner.close_timeout = EXIT_TIMEOUT
    await fake.owner.close_thread('thread')
    assert fake.owner.live_count() == 0


@pytest.mark.asyncio
@pytest.mark.parametrize('route', ['command', 'close', 'lease', 'shutdown'])
async def test_unverified_close_stops_its_leftover_at_the_next_action(synthetic_browser, route):
    owner = synthetic_browser.owner
    await owner.run('thread', ['snapshot'], lease_id='lease')
    runtime = owner._sessions['thread']
    runtime.attempt = sessions.CommandResult(-1, '', '', completion='unknown')
    failure = await owner._record_failure(runtime, sessions.BrowserSessionCleanupError('ownership unresolved'))
    assert failure.recovery == 'restart' and runtime.record.terminal_state == 'death_unverified'
    daemon = synthetic_browser.children[runtime.record.session]
    daemon.kill()  # The daemon ended without acknowledging; wait until it has, or the next action can race its exit.
    await asyncio.to_thread(daemon.wait, EXIT_TIMEOUT)
    if route == 'command':
        result = await owner.run('thread', ['snapshot'], lease_id='lease')
        fresh = owner._sessions['thread']
        assert fresh is not runtime and fresh.record.session != runtime.record.session
        assert 'restart CORSIA' not in result
        await owner.close_thread('thread')
    elif route == 'close':
        assert await owner.close_thread('thread') == 'Browser session closed.'
    elif route == 'lease':
        await owner.terminate_lease('lease')
    else:
        await owner.shutdown()
    assert runtime.record.terminal_state == 'closed' and not runtime.leftover
    assert owner.live_count() == 0


@pytest.mark.asyncio
async def test_unprovable_leftover_is_left_named_and_the_thread_starts_fresh(synthetic_browser, caplog):
    # The running daemon's program no longer matches the one recorded at launch, so it can't be proven ours:
    # never signalled.
    owner = synthetic_browser.owner
    await owner.run('thread', ['snapshot'])
    runtime = owner._sessions['thread']
    daemon = synthetic_browser.children[runtime.record.session]
    other = dataclasses.replace(runtime.record.binding, executable='not-the-recorded-program')
    runtime.record = dataclasses.replace(runtime.record, binding=other)
    runtime.attempt = sessions.CommandResult(-1, '', '', completion='unknown')
    await owner._record_failure(runtime, sessions.BrowserSessionCleanupError('ownership unresolved'))
    # Red at be8b2f57d: the close answered 'Browser session closed.' while the daemon still ran.
    assert await owner.close_thread('thread') == 'Browser session ended; CORSIA could not confirm all of it closed.'
    assert runtime.leftover and daemon.poll() is None
    assert 'daemon=left chrome=gone' in caplog.text and 'ownership unresolved' not in caplog.text
    await owner.run('thread', ['snapshot'])
    assert owner._sessions['thread'] is not runtime
    await owner.close_thread('thread')


@pytest.mark.parametrize('leftover', [False, True])
def test_a_reaped_command_claims_closed_only_when_nothing_was_left(leftover):
    from host_access import browser_session_reap
    message = browser_session_reap.reaped_message(SimpleNamespace(leftover=leftover))
    assert 'stopped responding' in message and 'fresh browser starts' in message
    assert ('closed it' in message) is (not leftover)
    # A Chrome left on the saved profile makes the next saved-profile launch refuse, so a fresh start is conditional.
    assert ('once nothing is left holding its profile' in message) is leftover


@pytest.mark.asyncio
async def test_acknowledged_slow_exit_stays_pending(synthetic_browser):
    owner = synthetic_browser.owner
    synthetic_browser.env_changes['TEST_HOLD_EXIT'] = '1'
    await owner.run('thread', ['snapshot'])
    runtime = owner._sessions['thread']
    # The acknowledgement is awaited to completion, never raced; only the held exit is bounded.
    runtime.close_task = asyncio.create_task(owner._request_close(runtime))
    await runtime.close_task
    owner.close_timeout = 0.01
    with pytest.raises(sessions.BrowserSessionCleanupError) as caught:
        await owner.close_thread('thread')
    task = runtime.close_task
    assert task.done() and task.exception() is None
    assert caught.value.recovery == 'pending'
    synthetic_browser.release_exit(runtime.record.session)
    owner.close_timeout = EXIT_TIMEOUT
    await owner.close_thread('thread')
    assert owner.live_count() == 0


@pytest.mark.asyncio
@pytest.mark.parametrize('gate', ['lease', 'shutdown'])
async def test_queued_admission_rejection_has_no_cleanup_effect(synthetic_browser, gate):
    owner = synthetic_browser.owner
    await owner.run('thread', ['snapshot'], lease_id='lease')
    runtime = owner._sessions['thread']
    before = runtime.record
    await runtime.command_lock.acquire()
    task = asyncio.create_task(owner.run('thread', ['snapshot']))
    try:
        for _ in range(100):
            if owner.active_command_count():
                break
            await asyncio.sleep(0.01)
        assert owner.active_command_count() == 1
        if gate == 'lease':
            owner._closed_leases.add('lease')
        else:
            owner._shutting_down = True
    finally:
        runtime.command_lock.release()
    with pytest.raises(sessions.BrowserSessionError, match='admission is closed'):
        await task
    assert runtime.record == before
    await owner.close_thread('thread')


@pytest.mark.asyncio
async def test_cancelled_command_is_cleaned_up_before_a_fresh_browser(synthetic_browser, monkeypatch):
    from host_access import browser_cli
    owner = synthetic_browser.owner
    await owner.run('thread', ['snapshot'])
    runtime = owner._sessions['thread']
    invoke = owner._invoke
    monkeypatch.setattr(owner, '_invoke', AsyncMock(side_effect=browser_cli.CommandCancelled(
        sessions.CommandResult(-1, '', '', completion='unknown'))))
    with pytest.raises(asyncio.CancelledError):
        await owner.run('thread', ['snapshot'])
    # Cancelled: the runtime stays the thread's until its next action, so nothing new is admitted meanwhile.
    assert owner._sessions['thread'] is runtime and runtime.record.terminal_state == 'death_unverified'
    monkeypatch.setattr(owner, '_invoke', invoke)
    await owner.run('thread', ['snapshot'])
    assert runtime.record.terminal_state == 'closed' and owner._sessions['thread'] is not runtime
    await owner.close_thread('thread')


@pytest.mark.asyncio
async def test_an_action_during_the_reap_waits_and_the_fresh_browser_is_never_signalled(synthetic_browser, monkeypatch):
    from host_access import browser_cli, browser_session_launch, browser_session_reap, processes
    owner = synthetic_browser.owner
    await owner.run('thread', ['snapshot'])
    runtime = owner._sessions['thread']
    invoke = owner._invoke
    monkeypatch.setattr(owner, '_invoke', AsyncMock(side_effect=browser_cli.CommandCancelled(
        sessions.CommandResult(-1, '', '', completion='unknown'))))
    with pytest.raises(asyncio.CancelledError):
        await owner.run('thread', ['snapshot'])
    monkeypatch.setattr(owner, '_invoke', invoke)
    assert runtime.record.terminal_state == 'death_unverified'
    signalled, closed = [], []
    stop, close_after_failure = processes.stop_orphan_group, browser_session_launch.close_after_failure

    def recording_stop(pid, *args, **kwargs):
        signalled.append(pid)
        return stop(pid, *args, **kwargs)

    async def recording_close(target, cause=None):
        closed.append(target)
        return await close_after_failure(target, cause)
    monkeypatch.setattr(processes, 'stop_orphan_group', recording_stop)
    monkeypatch.setattr(browser_session_launch, 'close_after_failure', recording_close)
    entered, held = asyncio.Event(), asyncio.Event()
    daemon_gone = browser_session_reap._daemon_gone

    def held_stop(*args):
        asyncio.run_coroutine_threadsafe(_set(entered), loop).result()
        asyncio.run_coroutine_threadsafe(held.wait(), loop).result()
        return daemon_gone(*args)
    loop = asyncio.get_running_loop()
    monkeypatch.setattr(browser_session_reap, '_daemon_gone', held_stop)
    first = asyncio.create_task(owner.run('thread', ['snapshot']))
    await asyncio.wait_for(entered.wait(), 5)
    second = asyncio.create_task(owner.run('thread', ['snapshot']))
    await asyncio.sleep(0.3)
    # Mid-stop: the second action waits on the reap, and nothing new is admitted for the thread meanwhile.
    assert not second.done() and owner._sessions['thread'] is runtime
    held.set()
    await asyncio.wait_for(asyncio.gather(first, second), 30)
    fresh = owner._sessions['thread']
    assert fresh is not runtime and fresh.record.binding.pid != runtime.record.binding.pid
    assert set(signalled) <= {runtime.record.binding.pid} and closed == [runtime]
    assert synthetic_browser.children[fresh.record.session].poll() is None
    await owner.close_thread('thread')


async def _set(event):
    event.set()


@pytest.mark.asyncio
async def test_a_failed_chrome_close_after_a_refused_close_still_names_the_refusal(caplog):
    # The returned cleanup error replaces the close's own cause in the caller's log line, so this line keeps it.
    from types import SimpleNamespace
    from host_access import browser_session_launch
    from host_access.browser_identity import BrowserIdentityChanged

    async def close_fails():
        raise OSError('chrome close failed')
    runtime = SimpleNamespace(chrome=SimpleNamespace(close=close_fails))
    try:  # As _observe raises it: the identity error wrapped in a cleanup error.
        raise sessions.BrowserSessionCleanupError('browser connected peer identity changed') from BrowserIdentityChanged('x')
    except sessions.BrowserSessionCleanupError as exc:
        cause = exc
    assert isinstance(await browser_session_launch.close_after_failure(runtime, cause), sessions.BrowserSessionCleanupError)
    assert runtime.chrome is not None
    assert '(after BrowserSessionCleanupError from BrowserIdentityChanged)' in caplog.text
    assert 'peer identity changed' not in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize('method', ['command', 'close'])
@pytest.mark.parametrize('recovery', ['pending', 'restart'])
async def test_tool_preserves_cleanup_disposition(monkeypatch, method, recovery):
    from tools import browser, browser_runtime
    monkeypatch.setattr(browser_runtime, '_check_installed', lambda: None)
    failure = sessions.BrowserSessionCleanupError('private-path', recovery=recovery)
    name = 'run_browser' if method == 'command' else 'close_browser'
    monkeypatch.setattr(browser_runtime.PROCESS_OWNER, name, AsyncMock(side_effect=failure))
    result = await browser._run(['snapshot'], thread_id='thread') if method == 'command' else await browser.BrowserCloseTool().execute(_thread_id='thread')
    assert result == failure.tool_message and 'private-path' not in result
    assert 'inform the user' not in result and 'restart CORSIA' not in result
