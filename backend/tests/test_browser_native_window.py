"""Readiness bounds the owned Chrome window and its first frame separately."""
import asyncio

import pytest

from tests import browser_native_window as window


def test_display_discovery_uses_chrome_owned_by_socket(monkeypatch):
    class Process:
        info = {'cmdline': ['chrome', '--user-data-dir=/actual/profile']}
        def environ(self):
            return {'AGENT_BROWSER_SOCKET_DIR': '/owned', 'DISPLAY': ':42', 'XAUTHORITY': '/auth'}
    monkeypatch.setattr(window.psutil, 'process_iter', lambda _attrs: [Process()])
    environment, profile = window.x_environment('/owned')
    assert (environment['DISPLAY'], environment['XAUTHORITY'], profile) == (':42', '/auth', '/actual/profile')
    assert window.x_environment('/other') is None


@pytest.mark.asyncio
async def test_x_command_kills_probe_on_cancellation(monkeypatch):
    class Process:
        returncode = None
        killed = False
        async def communicate(self): await asyncio.Event().wait()
        def kill(self): self.killed = True
        async def wait(self): pass
    process = Process()
    async def create(*_args, **_kwargs): return process
    monkeypatch.setattr(window.asyncio, 'create_subprocess_exec', create)
    task = asyncio.create_task(window.x_command('xwininfo'))
    await asyncio.sleep(0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert process.killed


@pytest.mark.asyncio
async def test_wait_retries_discovery_and_uses_actual_profile(monkeypatch):
    discoveries = iter([None, ({'DISPLAY': ':owned'}, '/tmp/actual-profile')])
    commands = []
    seen_sockets = []

    def discover(socket_dir):
        seen_sockets.append(socket_dir)
        return next(discoveries)

    monkeypatch.setattr(window, 'x_environment', discover)
    monkeypatch.setattr(window.shutil, 'which', lambda name: name)

    async def command(executable, *args, environment):
        commands.append((args, environment))
        if args == ('-root', '-tree'):
            return {'exit': 0, 'output': '  0xabc "Chrome /tmp/actual-profile"\n'}
        return {'exit': 0, 'output': 'Map State: IsViewable'}

    class Cast:
        def __init__(self, endpoint, send):
            self.send = send

        async def run(self):
            self.send('{"data":"frame"}')
            await asyncio.Event().wait()

    monkeypatch.setattr(window, 'x_command', command)
    monkeypatch.setattr(window.browser_screencast, 'PaneScreencast', Cast)
    await window.wait_for_headed_window('endpoint', '/owned/sockets')
    assert seen_sockets == ['/owned/sockets', '/owned/sockets']
    assert commands == [(('-root', '-tree'), {'DISPLAY': ':owned'}),
                        (('-id', '0xabc'), {'DISPLAY': ':owned'})]


@pytest.mark.asyncio
async def test_a_screencast_that_ends_before_its_first_frame_names_its_own_error(monkeypatch):
    # Waiting on the frame alone turned this into the budget's timeout, which hides the cause.
    real_timeout = asyncio.timeout
    monkeypatch.setattr(window.asyncio, 'timeout', lambda _seconds: real_timeout(1))
    monkeypatch.setattr(window.shutil, 'which', lambda name: name)
    monkeypatch.setattr(window, 'x_environment', lambda socket_dir: ({'DISPLAY': ':owned'}, '/actual'))

    async def command(executable, *args, environment):
        if args == ('-root', '-tree'):
            return {'exit': 0, 'output': '  0xabc "Chrome /actual"\n'}
        return {'exit': 0, 'output': 'Map State: IsViewable'}

    class Cast:
        def __init__(self, endpoint, send):
            pass

        async def run(self):
            raise window.browser_screencast.BrowserSessionError("This page couldn't be shown")

    monkeypatch.setattr(window, 'x_command', command)
    monkeypatch.setattr(window.browser_screencast, 'PaneScreencast', Cast)
    with pytest.raises(AssertionError, match="ended before its first frame: BrowserSessionError") as raised:
        await window.wait_for_headed_window('endpoint', '/owned/sockets')
    assert isinstance(raised.value.__cause__, window.browser_screencast.BrowserSessionError)


@pytest.mark.asyncio
@pytest.mark.parametrize('phase', ['discovery', 'map', 'frame'])
async def test_each_readiness_phase_has_its_own_budget(monkeypatch, phase):
    real_timeout = asyncio.timeout
    budgets = []

    def short_timeout(seconds):
        budgets.append(seconds)
        return real_timeout(0.01)

    async def inline(function, *args):
        # The thread hop can outlast the 10 ms budget on a loaded runner and end the wait in discovery.
        return function(*args)

    monkeypatch.setattr(window.asyncio, 'timeout', short_timeout)
    monkeypatch.setattr(window.asyncio, 'to_thread', inline)
    monkeypatch.setattr(window.shutil, 'which', lambda name: name)
    monkeypatch.setattr(window, 'x_environment', lambda socket_dir: None if phase == 'discovery'
                        else ({'DISPLAY': ':owned'}, '/actual'))

    async def command(executable, *args, environment):
        if phase == 'map':
            await asyncio.Event().wait()
        if args == ('-root', '-tree'):
            return {'exit': 0, 'output': '  0xabc "Chrome /actual"\n'}
        return {'exit': 0, 'output': 'Map State: IsViewable'}

    class Cast:
        def __init__(self, endpoint, send):
            pass

        async def run(self):
            await asyncio.Event().wait()

    monkeypatch.setattr(window, 'x_command', command)
    monkeypatch.setattr(window.browser_screencast, 'PaneScreencast', Cast)
    message = {'discovery': 'no owned X display', 'map': 'window never mapped',
               'frame': 'first frame did not arrive'}[phase]
    with pytest.raises(AssertionError, match=message) as raised:
        await window.wait_for_headed_window('endpoint', '/owned/sockets')
    if phase == 'frame':
        assert budgets[:2] == [window.PHASE_SECONDS] * 2
        assert 'window mapped in ' in str(raised.value)
        assert 'frame waited ' in str(raised.value)
    else:
        assert budgets == [window.PHASE_SECONDS]
        assert 'frame' not in str(raised.value)
