"""A close the daemon acknowledged but was slow to finish: the thread's next command goes on once it is gone (#5245)."""
import asyncio

import psutil
import pytest
from host_access import browser_identity as identity, browser_session_commands as commands, browser_session_reap as reap
from host_access import browser_sessions as sessions
from tests.browser_process_fixture import EXIT_TIMEOUT, synthetic_browser  # noqa: F401


@pytest.fixture
async def slow_close(synthetic_browser, monkeypatch):
    """A session whose daemon acknowledged its close and was still exiting when the close stopped waiting."""
    fake = synthetic_browser
    owner = fake.owner
    fake.env_changes['TEST_HOLD_EXIT'] = '1'
    await owner.run('thread', ['snapshot'])
    runtime = owner._sessions['thread']
    wait_closed = owner._wait_closed

    async def out_of_time(target):  # The acknowledgement got its full time; only the wait for the exit runs out.
        owner.close_timeout = 0.01
        await wait_closed(target)

    owner.close_timeout = EXIT_TIMEOUT
    monkeypatch.setattr(owner, '_wait_closed', out_of_time)
    with pytest.raises(sessions.BrowserSessionCleanupError) as caught:
        await owner.close_thread('thread')
    monkeypatch.setattr(owner, '_wait_closed', wait_closed)
    owner.close_timeout = EXIT_TIMEOUT
    assert caught.value.recovery == 'pending' and runtime.close_acknowledged
    assert owner._sessions['thread'] is runtime and runtime.record.terminal_state == 'resetting'
    return runtime


def _exit(fake, runtime):
    fake.release_exit(runtime.record.session)
    fake.children[runtime.record.session].wait(timeout=EXIT_TIMEOUT)


async def test_the_next_command_starts_fresh_once_a_slow_close_has_finished(synthetic_browser, slow_close):
    fake, old = synthetic_browser, slow_close
    _exit(fake, old)

    answer = await fake.owner.run('thread', ['snapshot'])

    fresh = fake.owner._sessions['thread']
    assert fresh is not old and fresh.record.terminal_state == 'running'
    assert old.record.terminal_state == 'closed' and not old.leftover
    assert commands.SESSION_RESTARTED in answer
    assert commands.SESSION_RESTARTED not in await fake.owner.run('thread', ['snapshot'])


async def test_a_command_is_refused_while_a_slow_close_is_still_ending(synthetic_browser, slow_close):
    fake, old = synthetic_browser, slow_close
    for _ in range(2):
        with pytest.raises(sessions.BrowserSessionCleanupError) as refused:
            await fake.owner.run('thread', ['snapshot'])
        assert refused.value.recovery == 'pending'
    assert fake.owner._sessions['thread'] is old and old.record.terminal_state == 'resetting'
    assert fake.children[old.record.session].poll() is None  # Never signalled.
    assert not fake.owner._restart_notices


@pytest.mark.parametrize('unreadable', [psutil.AccessDenied(), OSError('io'), identity.BrowserIdentityError('changed')])
async def test_a_daemon_that_cannot_be_read_counts_as_still_ending(synthetic_browser, slow_close, monkeypatch, unreadable):
    fake, old = synthetic_browser, slow_close
    _exit(fake, old)

    def unread(_binding):
        raise unreadable

    monkeypatch.setattr(reap, '_daemon_birth', unread)
    with pytest.raises(sessions.BrowserSessionCleanupError) as refused:
        await fake.owner.run('thread', ['snapshot'])
    assert refused.value.recovery == 'pending' and fake.owner._sessions['thread'] is old


async def test_a_close_the_daemon_never_acknowledged_is_not_finished_for_it(synthetic_browser, slow_close):
    fake, old = synthetic_browser, slow_close
    _exit(fake, old)
    old.close_task = None  # As when a client was still unsettled, so the close was never requested.
    with pytest.raises(sessions.BrowserSessionCleanupError) as refused:
        await fake.owner.run('thread', ['snapshot'])
    assert refused.value.recovery == 'pending' and fake.owner._sessions['thread'] is old


@pytest.mark.parametrize('exited', [True, False])
async def test_another_chat_drops_a_slow_close_only_once_it_has_finished(synthetic_browser, slow_close, exited):
    """The way a chat opening on the same saved profile looks at the browsers that still hold it."""
    fake, old = synthetic_browser, slow_close
    if exited:
        _exit(fake, old)
    assert await reap.reap_ended(fake.owner, old) is exited
    assert ('thread' in fake.owner._sessions) is not exited


async def test_a_browser_still_ending_is_left_without_waiting_for_a_close_under_way(synthetic_browser, slow_close):
    fake, old = synthetic_browser, slow_close
    async with old.command_lock:  # Held by a browser_close that is still waiting for the old browser.
        assert await asyncio.wait_for(reap.reap_ended(fake.owner, old), EXIT_TIMEOUT) is False
    assert fake.owner._sessions['thread'] is old


async def test_a_close_that_finishes_first_leaves_nothing_to_drop(synthetic_browser, slow_close):
    fake, old = synthetic_browser, slow_close
    _exit(fake, old)
    async with old.command_lock:
        waiting = asyncio.create_task(reap.reap_ended(fake.owner, old))
        while not old.command_lock._waiters:  # Past its look at the process, waiting for the close under way.
            await asyncio.sleep(0)
        await fake.owner._remove_runtime(old)
    assert await asyncio.wait_for(waiting, EXIT_TIMEOUT) is True
    assert not fake.owner._restart_notices and fake.owner.live_count() == 0


async def test_browser_close_still_finishes_a_slow_close(synthetic_browser, slow_close):
    fake, old = synthetic_browser, slow_close
    _exit(fake, old)
    assert await fake.owner.close_thread('thread', agent_close=True) == 'Browser session closed.'
    assert fake.owner.live_count() == 0 and not fake.owner._restart_notices
