"""A close the daemon acknowledged but was slow to finish: the thread's next command goes on once it is gone (#5245)."""
import asyncio
import threading
from unittest.mock import AsyncMock

import psutil
import pytest
from host_access import browser_grant_cleanup, browser_grant_copy, browser_grant_records as records
from host_access import browser_identity as identity, browser_launch
from host_access import browser_session_commands as commands, browser_session_launch as launch
from host_access import browser_session_reap as reap, browser_sessions as sessions
from tests.browser_process_fixture import EXIT_TIMEOUT, synthetic_browser  # noqa: F401


@pytest.fixture
def saved_profile(tmp_path, monkeypatch):
    """Every chat belongs to one person, so all of them open on the same saved profile; each test has its own."""
    monkeypatch.setattr(browser_launch, '_owner_key', lambda _thread_id: tmp_path.name)
    return str(browser_launch.profile_dir('thread'))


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


@pytest.mark.parametrize('clear_pending', [False, True])
async def test_another_chat_opens_on_the_saved_profile_once_a_slow_close_has_finished(
        synthetic_browser, saved_profile, slow_close, clear_pending, monkeypatch):
    fake, old = synthetic_browser, slow_close
    assert old.record.profile == saved_profile
    cleared = AsyncMock(return_value=True)
    monkeypatch.setattr(browser_grant_cleanup, '_clear_site', cleared)  # The synthetic Chrome has no sites to clear.
    if clear_pending:
        records.end(saved_profile, 'https://example.com')
        assert records.fenced(saved_profile)
    _exit(fake, old)

    answer = await fake.owner.run('other', ['snapshot'])

    other = fake.owner._sessions['other'].record
    assert 'thread' not in fake.owner._sessions and old.record.terminal_state == 'closed' and not old.leftover
    assert other.profile == saved_profile and other.copy_of is None and other.terminal_state == 'running'
    assert "Saved sign-in wasn't used" not in answer and commands.SESSION_RESTARTED not in answer
    # A site still owed its clear is cleared by the fresh browser's launch, before the command runs.
    assert cleared.await_count == clear_pending and not records.fenced(saved_profile)
    # The chat whose browser it was is the one told, when it comes back.
    assert fake.owner._restart_notices == {'thread': commands.SESSION_RESTARTED}


@pytest.mark.parametrize('order', [('other', 'thread'), ('thread', 'other')])
async def test_a_chat_refused_while_a_slow_close_was_ending_is_let_in_after_it(
        synthetic_browser, saved_profile, slow_close, order, monkeypatch):
    """A site is still owed its clear, so the early command is refused and leaves a session that never started."""
    fake, old = synthetic_browser, slow_close
    cleared = AsyncMock(return_value=True)
    monkeypatch.setattr(browser_grant_cleanup, '_clear_site', cleared)
    monkeypatch.setattr(launch.browser_copy_state, 'read', AsyncMock(return_value={'cookies': [], 'origins': []}))
    records.end(saved_profile, 'https://example.com')
    with pytest.raises(sessions.BrowserSessionError):
        await fake.owner.run('other', ['snapshot'])
    assert fake.owner._sessions['other'].record.copy_of == 'thread' and fake.owner._sessions['thread'] is old
    _exit(fake, old)

    for thread_id in order:
        await fake.owner.run(thread_id, ['snapshot'])

    first, second = (fake.owner._sessions[thread_id].record for thread_id in order)
    assert first.profile == saved_profile and first.copy_of is None
    assert second.profile is None and second.copy_of == order[0]
    assert first.terminal_state == second.terminal_state == 'running'
    assert cleared.await_count == 1 and not records.fenced(saved_profile)


async def test_two_commands_of_a_refused_chat_choose_its_profile_once(synthetic_browser, saved_profile, slow_close, monkeypatch):
    """Both look at the finished browser at once; the later look ends when the first command's browser is running."""
    fake, old = synthetic_browser, slow_close
    monkeypatch.setattr(browser_grant_cleanup, '_clear_site', AsyncMock(return_value=True))
    monkeypatch.setattr(launch.browser_copy_state, 'read', AsyncMock(return_value={'cookies': [], 'origins': []}))
    records.end(saved_profile, 'https://example.com')
    with pytest.raises(sessions.BrowserSessionError):
        await fake.owner.run('other', ['snapshot'])
    _exit(fake, old)
    exited, looks, both_looking, go_on = reap._exited, [], threading.Event(), threading.Event()
    one_at_a_time = threading.Lock()

    def look(binding):
        gone = exited(binding)
        with one_at_a_time:  # Both looks run in threads; exactly one of them is the first.
            looks.append(gone)
            first = len(looks) == 1
        if first:
            assert both_looking.wait(EXIT_TIMEOUT)
        else:
            both_looking.set()
            assert go_on.wait(EXIT_TIMEOUT)
        return gone

    monkeypatch.setattr(reap, '_exited', look)
    commands_sent = [asyncio.create_task(fake.owner.run('other', ['snapshot'])) for _ in range(2)]
    try:
        async with asyncio.timeout(EXIT_TIMEOUT):
            await asyncio.wait(commands_sent, return_when=asyncio.FIRST_COMPLETED)
    finally:
        go_on.set()
    await asyncio.gather(*commands_sent)
    await fake.owner.run('third', ['snapshot'])

    other, third = (fake.owner._sessions[thread_id].record for thread_id in ('other', 'third'))
    assert looks == [True, True]
    assert other.profile == saved_profile and other.copy_of is None
    assert third.profile is None and third.copy_of == 'other'


@pytest.fixture
async def copy_left(synthetic_browser, saved_profile, monkeypatch):
    """A session that never started, whose holder has closed: the session, its copy's path, and a call that writes it."""
    owner = synthetic_browser.owner
    monkeypatch.setattr(launch.browser_copy_state, 'read', AsyncMock(return_value={'cookies': [], 'origins': []}))
    write, begun, go_on, written = browser_grant_copy.write_state, threading.Event(), threading.Event(), threading.Event()

    def held(*args):
        begun.set()
        go_on.wait(EXIT_TIMEOUT)
        write(*args)
        written.set()

    monkeypatch.setattr(browser_grant_copy, 'write_state', held)
    await owner.run('thread', ['snapshot'])
    stopped = asyncio.create_task(owner.run('other', ['snapshot']))
    assert await asyncio.to_thread(begun.wait, EXIT_TIMEOUT)
    stopped.cancel()
    with pytest.raises(asyncio.CancelledError):
        await stopped
    await owner.close_thread('thread')
    waiting = owner._sessions['other']
    copy = browser_launch.copy_path(waiting.record.session)
    assert waiting.record.copy_of == 'thread' and launch.not_started(waiting) and not copy.exists()

    async def finish():
        go_on.set()
        assert await asyncio.to_thread(written.wait, EXIT_TIMEOUT) and copy.is_file()

    yield waiting, copy, finish
    go_on.set()


async def test_a_session_given_the_saved_profile_has_no_copy(synthetic_browser, saved_profile, copy_left):
    waiting, copy, finish = copy_left
    await finish()
    assert await reap.admit(synthetic_browser.owner, 'other', lease_id=None) is waiting
    assert waiting.record.profile == saved_profile and waiting.record.copy_of is None
    assert not copy.exists()


@pytest.mark.parametrize('ended_by', ['close', 'site clear'])
async def test_a_session_on_the_saved_profile_leaves_no_copy(
        synthetic_browser, saved_profile, copy_left, ended_by):
    owner, (waiting, copy, finish) = synthetic_browser.owner, copy_left
    assert await reap.admit(owner, 'other', lease_id=None) is waiting
    assert waiting.record.profile == saved_profile
    await finish()
    if ended_by == 'close':
        await owner.close_thread('other')
    else:
        records.end(saved_profile, 'https://example.com')
        await browser_grant_cleanup.clear_running(owner, saved_profile, 'example.com', 'revoked')
    assert not copy.exists()


async def test_another_chat_leaves_a_slow_close_that_is_still_ending(synthetic_browser, saved_profile, slow_close):
    fake, old = synthetic_browser, slow_close
    await fake.owner.run('other', ['snapshot'])
    other = fake.owner._sessions['other'].record
    assert other.profile is None and other.copy_of == 'thread'  # The profile is still held.
    assert fake.owner._sessions['thread'] is old and old.record.terminal_state == 'resetting'
    assert fake.children[old.record.session].poll() is None and not fake.owner._restart_notices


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
        async with asyncio.timeout(EXIT_TIMEOUT):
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
