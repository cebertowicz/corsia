"""Scoped owner control-flow tests. Real ownership proof is in owned_processes.

The previous autouse env=True/999999-second fixture is intentionally removed.
Only scheduling/formatting seams below are mocked; none claims daemon identity.
"""
import asyncio
from dataclasses import replace

import pytest
from host_access import browser_cdp, browser_cli, browser_launch, browser_sessions as sessions
from tests.browser_process_fixture import EXIT_TIMEOUT, synthetic_browser  # noqa: F401


async def test_opaque_sessions_and_canonical_native_argv(synthetic_browser):
    fake = synthetic_browser
    await fake.owner.run('raw-a', ['snapshot'])
    await fake.owner.run('raw-a', ['snapshot'])
    await fake.owner.run('raw-b', ['snapshot'])
    calls = [call for call in fake.calls if 'state' not in call]  # raw-b's start saves raw-a's sign-in first
    assert calls[0][2] == calls[1][2] != calls[2][2]
    for call in calls:
        assert call[0] == fake.owner._native.path
        assert call[1] == '--session'
        assert 'raw-a' not in call and 'raw-b' not in call
        assert '--namespace' not in call and 'close' not in call
    assert fake.owner.live_count() == 2
    await fake.owner.shutdown()


async def test_new_visible_session_is_headed_and_shared(synthetic_browser):
    fake = synthetic_browser
    await fake.owner.run("visible", ["open", "about:blank"], show_window=True)
    await fake.owner.run("headless", ["open", "about:blank"], show_window=False)
    visible, headless = (call for call in fake.calls if "state" not in call)
    assert "--headed" in visible
    assert "--headed" not in headless
    assert await fake.owner.is_shared("visible")
    assert not await fake.owner.is_shared("headless")
    await fake.owner.shutdown()


@pytest.mark.parametrize('existing', [False, True])
async def test_pane_open_shares_headless_without_host_window(synthetic_browser, monkeypatch, existing):
    from types import SimpleNamespace
    from host_access import browser_control, browser_pane, browser_session_commands
    fake = synthetic_browser
    notices, events = [], []
    monkeypatch.setattr(browser_pane, 'PROCESS_OWNER', SimpleNamespace(browser_sessions=lambda: fake.owner))
    monkeypatch.setattr(browser_control, 'announce_browser_opened', notices.append)
    monkeypatch.setattr(browser_session_commands, 'emit_product_event', lambda *args, **kwargs: events.append(args))
    if existing:
        await fake.owner.run('thread', ['open', 'about:blank'])
    await browser_pane.open_url('thread', 'https://example.test', 'token' if existing else None)
    record = fake.owner._sessions['thread'].record
    assert not record.show_window and record.shared
    assert '--headless=new' in fake.chrome_calls[0]
    assert all('--headed' not in call for call in fake.calls)
    assert notices == [] and events == []
    await fake.owner.shutdown()


async def test_first_open_does_not_probe_a_page_before_one_exists(synthetic_browser, monkeypatch):
    fake = synthetic_browser

    async def no_page_yet(_run):
        raise sessions.BrowserSessionError("no page exists before open")

    monkeypatch.setattr(browser_cdp, "page_endpoint", no_page_yet)
    assert (await fake.owner.run("thread", ["open", "about:blank"])).startswith("ok")
    with pytest.raises(sessions.BrowserSessionError, match="no page exists"):
        await fake.owner.run("thread", ["open", "about:blank"])
    await fake.owner.shutdown()


@pytest.mark.parametrize("has_chrome", [True, False])
async def test_chosen_chrome_is_a_launch_option_resolved_once(synthetic_browser, monkeypatch, tmp_path, has_chrome):
    chrome_path = tmp_path / "chrome"
    chrome_path.touch()
    chrome = str(chrome_path) if has_chrome else None
    fake = synthetic_browser
    resolved = []
    monkeypatch.setattr(browser_cli, "chrome_executable",
                        lambda: resolved.append(chrome) or (chrome, "system" if chrome else "default"))
    await fake.owner.run("visible", ["open", "about:blank"], show_window=True)
    await fake.owner.run("visible", ["snapshot"])
    await fake.owner.run("headless", ["snapshot"])
    assert resolved == [chrome]
    for call in fake.calls:
        launch = call[:call.index("--json")]
        assert launch[1] == "--session"
        assert launch[3:5] == ("--cdp", fake.owner._sessions['visible'].chrome.endpoint)
        assert "--executable-path" not in call
        # Never the person's own Chrome profile, in any form.
        assert "--user-data-dir" not in call
        if "--profile" in call:
            # The one CORSIA-owned profile, under the state root, and only on a session's first command.
            assert call[call.index("--profile") + 1].startswith(str(browser_launch.profile_root()) + "/")
    assert len(fake.chrome_calls) == 2
    if chrome:
        assert all(call[0] == chrome for call in fake.chrome_calls)
    assert "--headless=new" not in fake.chrome_calls[0]
    assert "--headless=new" in fake.chrome_calls[1]
    assert "--headed" in fake.calls[0]
    await fake.owner.shutdown()


@pytest.mark.parametrize(("initial", "requested"), [(False, True), (True, False)])
async def test_sharing_does_not_relaunch_or_unshare(synthetic_browser, monkeypatch, initial, requested):
    from host_access import browser_session_commands
    events = []
    monkeypatch.setattr(browser_session_commands, 'emit_product_event', lambda *args, **kwargs: events.append((args, kwargs)))
    fake = synthetic_browser
    await fake.owner.run("thread", ["open", "about:blank"], show_window=initial)
    runtime = fake.owner._sessions["thread"]
    chrome = runtime.chrome
    await fake.owner.run("thread", ["open", "about:blank"], show_window=requested)
    assert runtime.chrome is chrome
    assert runtime.record.show_window is initial
    assert runtime.record.shared
    assert await fake.owner.is_shared("thread")
    assert len(fake.chrome_calls) == 1
    assert ("--headed" in fake.calls[-1]) is initial
    assert events == ([(('browser_pane', 'shared_on_demand'), {'thread_id': 'thread'})] if requested else [])
    # A later launch reads the original mode even after sharing changed.
    from host_access import browser_session_launch
    await runtime.chrome.close()
    await browser_session_launch.start_chrome(fake.owner, runtime)
    assert ("--headless=new" not in fake.chrome_calls[-1]) is initial
    await fake.owner.shutdown()


@pytest.mark.parametrize("declared", [True, False])
async def test_person_step_shares_only_once_declared(synthetic_browser, monkeypatch, declared):
    from host_access import browser_control, browser_session_commands
    from host_access.browser_session_state import BrowserSessionError
    events, opened = [], []
    monkeypatch.setattr(browser_session_commands, 'emit_product_event', lambda *args, **kwargs: events.append(args))
    monkeypatch.setattr(browser_control, 'announce_browser_opened', opened.append)

    async def endpoint(_run):
        return 'ws://page.test'

    async def declare(*_args, **_kwargs):
        if not declared:
            raise BrowserSessionError("declined")

    monkeypatch.setattr(browser_cdp, 'page_endpoint', endpoint)
    monkeypatch.setattr(browser_control, 'declare_person_step', declare)
    fake = synthetic_browser
    await fake.owner.run("thread", ["open", "about:blank"], show_window=False)
    if declared:
        await fake.owner.declare_person_step("thread", "Solve the check")
    else:
        with pytest.raises(BrowserSessionError):
            await fake.owner.declare_person_step("thread", "Solve the check")
    # A refused declaration leaves the session headless and unannounced.
    assert fake.owner._sessions["thread"].record.shared is declared
    assert opened == (["thread"] if declared else [])
    assert events == ([('browser_pane', 'shared_on_demand')] if declared else [])
    await fake.owner.shutdown()


async def test_active_count_includes_running_and_queued(synthetic_browser, monkeypatch):
    fake = synthetic_browser
    await fake.owner.run('thread', ['snapshot'])
    entered, release, queued = asyncio.Event(), asyncio.Event(), asyncio.Event()
    original = fake.invoke
    admit = fake.owner._admit

    async def observe_admission(*args, **kwargs):
        runtime = await admit(*args, **kwargs)
        if entered.is_set():
            queued.set()
        return runtime

    async def paused(argv, *, timeout):
        entered.set()
        await release.wait()
        return await original(argv, timeout=timeout)

    monkeypatch.setattr(fake.owner, '_invoke', paused)
    monkeypatch.setattr(fake.owner, '_admit', observe_admission)
    first = asyncio.create_task(fake.owner.run('thread', ['snapshot']))
    await entered.wait()
    second = asyncio.create_task(fake.owner.run('thread', ['snapshot']))
    # Admission returns and the second action queues behind the first.
    await asyncio.wait_for(queued.wait(), EXIT_TIMEOUT)
    assert fake.owner.active_command_count() == 2
    second.cancel()
    with pytest.raises(asyncio.CancelledError):
        await second
    assert fake.owner.active_command_count() == 1
    release.set()
    await first
    assert fake.owner.active_command_count() == 0
    await fake.owner.shutdown()


@pytest.mark.parametrize('followup', ['new', 'thread'])
async def test_lease_fences_new_and_unlabelled_bound_work(synthetic_browser, monkeypatch, followup):
    fake = synthetic_browser
    await fake.owner.run('thread', ['snapshot'], lease_id='lease')
    entered, release = asyncio.Event(), asyncio.Event()
    original = fake.owner._close_runtime

    async def paused(runtime, *, shutdown=False):
        entered.set()
        await release.wait()
        await original(runtime, shutdown=shutdown)

    monkeypatch.setattr(fake.owner, '_close_runtime', paused)
    task = asyncio.create_task(fake.owner.terminate_lease('lease'))
    await entered.wait()
    try:
        with pytest.raises(sessions.BrowserSessionError, match='admission is closed|session unavailable'):
            await fake.owner.run(followup, ['snapshot'],
                                 lease_id='lease' if followup == 'new' else None)
        assert len(fake.calls) == 1
    finally:
        release.set()
        await task


async def test_shutdown_cleanup_is_concurrent(synthetic_browser, monkeypatch):
    """Only scheduling proof: cleanup is deliberately substituted here."""
    owner = synthetic_browser.owner
    await owner._pin_native()
    await owner._admit('a', lease_id=None)
    await owner._admit('b', lease_id=None)
    entered, release = asyncio.Event(), asyncio.Event()
    calls = []

    async def prove(runtime, *, shutdown=False):
        assert shutdown
        calls.append(runtime)
        if len(calls) == 2:
            entered.set()
        await release.wait()
        await owner._remove_runtime(runtime)

    monkeypatch.setattr(owner, '_close_runtime', prove)
    task = asyncio.create_task(owner.shutdown())
    try:
        await asyncio.wait_for(entered.wait(), 1)
    finally:
        release.set()
        await task
    assert owner.live_count() == 0


async def test_shared_pid_guard_does_not_signal(synthetic_browser, caplog):
    fake = synthetic_browser
    await fake.owner.run('thread', ['snapshot'])
    first = fake.owner._sessions['thread'].record
    other = await fake.owner._admit('other', lease_id=None)
    # Corrupt in-memory ownership deliberately; this exercises the guard, not binding.
    other.record = replace(other.record, binding=first.binding)
    # The close fails on the shared identity and its record is dropped, but a pid two records name is left alone.
    await fake.owner.close_thread('thread')
    assert 'BrowserSessionCleanupError' in caplog.text and 'daemon=left' in caplog.text
    assert fake.children[first.session].poll() is None and 'thread' not in fake.owner._sessions
    assert len(fake.calls) == 1


async def test_no_sessions_shutdown_never_calls_cli(synthetic_browser):
    await synthetic_browser.owner.shutdown()
    assert not synthetic_browser.calls


async def test_unlaunched_empty_session_can_retire(synthetic_browser):
    fake = synthetic_browser
    await fake.owner._pin_native()
    await fake.owner._admit('thread', lease_id=None)
    await fake.owner.close_thread('thread')
    assert fake.owner.live_count() == 0 and not fake.calls


@pytest.mark.parametrize('kwargs', [{'thread_id': '', 'args': ['snapshot']},
                                  {'thread_id': 'a', 'args': []},
                                  {'thread_id': 'a', 'args': ['close']},
                                  {'thread_id': 'a', 'args': ['snapshot'], 'timeout': 0}])
async def test_input_refusal_before_admission(synthetic_browser, kwargs):
    with pytest.raises(sessions.BrowserSessionError):
        await synthetic_browser.owner.run(**kwargs)
    assert not synthetic_browser.calls


def test_model_output_redacts_private_binding(synthetic_browser):
    owner = synthetic_browser.owner
    from host_access.browser_identity import DaemonBinding, BrowserSidecars
    binding = DaemonBinding(23456, 'birth', 'exe', BrowserSidecars(23456, 0, '0.27.0'))
    record = sessions.BrowserSessionRecord('raw-thread', 'opaque-session',
                                          lease_id='private-lease', binding=binding)
    result = owner._model_result(sessions.CommandResult(
        0, f'raw-thread opaque-session private-lease price=23456 {owner.socket_dir}', ''), record)
    assert result == ('[browser-thread] [browser-session] [browser-lease] '
                      'price=23456 [browser-runtime]')
    assert owner._model_result(sessions.CommandResult(1, 'secret', 'opaque-session 23456'), record) == (
        'Error: agent-browser command failed: [browser-session] 23456')


async def test_randomness_and_lease_binding(synthetic_browser, monkeypatch):
    owner = synthetic_browser.owner
    await owner._pin_native()
    requested = []
    def opaque(count):
        requested.append(count)
        return 'opaque-session'
    monkeypatch.setattr(sessions.secrets, 'token_urlsafe', opaque)
    first = await owner._admit('thread', lease_id=None)
    assert requested == [12]
    assert first.record.session == 'opaque-session'
    assert await owner._admit('thread', lease_id='lease') is first
    with pytest.raises(sessions.BrowserSessionError, match='another lease'):
        await owner._admit('thread', lease_id='other')


async def test_busy_person_step_does_not_block_close(synthetic_browser, monkeypatch):
    from host_access import browser_step_lifecycle
    fake = synthetic_browser
    await fake.owner.run('thread', ['snapshot'])
    monkeypatch.setattr(browser_step_lifecycle, 'has_step', lambda _: True)

    async def busy(_command):
        raise sessions.BrowserSessionError(browser_cli.BROWSER_BUSY)

    monkeypatch.setattr(browser_cdp, 'page_endpoint', busy)
    assert await fake.owner.close_thread('thread') == 'Browser session closed.'
    assert fake.owner.live_count() == 0


async def test_timeout_fences_queued_effect_before_cleanup(synthetic_browser, monkeypatch):
    fake = synthetic_browser
    await fake.owner.run('thread', ['snapshot'])
    entered, release = asyncio.Event(), asyncio.Event()
    async def timed_out(argv, *, timeout):
        entered.set()
        await release.wait()
        return sessions.CommandResult(-1, '', '', timed_out=True)
    monkeypatch.setattr(fake.owner, '_invoke', timed_out)
    first = asyncio.create_task(fake.owner.run('thread', ['snapshot']))
    await entered.wait()
    closing = asyncio.create_task(fake.owner.close_thread('thread'))
    await asyncio.sleep(0)  # Close has queued for the command lock before the next effect.
    queued = asyncio.create_task(fake.owner.run('thread', ['snapshot']))
    await asyncio.sleep(0)
    release.set()
    assert 'timed out' in await first
    await closing
    with pytest.raises(sessions.BrowserSessionError):
        await queued
    assert fake.owner.live_count() == 0
    assert fake.owner.active_command_count() == 0


@pytest.mark.parametrize('wait_args', [['wait', '--load', 'networkidle'], ['wait', '#ready']])
async def test_timed_out_wait_keeps_the_session_running(synthetic_browser, wait_args):
    fake = synthetic_browser
    await fake.owner.run('thread', ['open', 'about:blank'])
    runtime = fake.owner._sessions['thread']
    fake.result = sessions.CommandResult(-1, '', '', timed_out=True)
    assert await fake.owner.run('thread', wait_args, timeout=15) == browser_cli.WAIT_TIMED_OUT
    assert runtime.record.terminal_state == 'running' and fake.owner.live_count() == 1
    fake.result = sessions.CommandResult(0, '', '')
    await fake.owner.run('thread', ['snapshot'])
    await fake.owner.shutdown()


async def test_interrupted_wait_preserves_the_session(synthetic_browser):
    fake = synthetic_browser
    await fake.owner.run('thread', ['open', 'about:blank'])
    fake.result = sessions.CommandResult(-1, '', '', completion='interrupted')
    assert 'still running' in await fake.owner.run('thread', ['wait', '--load', 'networkidle'])
    assert fake.owner.live_count() == 1
    await fake.owner.shutdown()


async def test_timed_out_non_wait_command_preserves_the_session(synthetic_browser):
    fake = synthetic_browser
    await fake.owner.run('thread', ['open', 'about:blank'])
    fake.result = sessions.CommandResult(-1, '', '', timed_out=True)
    assert 'timed out' in await fake.owner.run('thread', ['snapshot'])
    assert fake.owner.live_count() == 1
    await fake.owner.shutdown()
