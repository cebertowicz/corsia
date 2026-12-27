"""Owned browser listeners, launch defaults and process cleanup."""
from __future__ import annotations

import asyncio
import json
import os
import socket
import subprocess
import sys
import time
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock

import psutil
import pytest

from host_access import (browser_chrome, browser_cli, browser_download, browser_launch, browser_orphan,
                         browser_owner_lock, browser_ports, browser_session_launch)
from host_access.browser_identity import BrowserPidAbsent
from host_access.browser_session_state import BrowserRuntime, BrowserSessionRecord
from tools.host_path_policy import ProtectedHostPathPolicy
from tests.browser_process_fixture import synthetic_browser  # noqa: F401
from tests.browser_restricted_ports_fixture import waiting_port


def test_ports_are_distinct_reserved_and_free_checked(monkeypatch):
    occupied = socket.socket()
    occupied.bind(('127.0.0.1', 0))
    busy = occupied.getsockname()[1]
    available = socket.socket()
    available.bind(('127.0.0.1', 0))
    free = available.getsockname()[1]
    available.close()
    monkeypatch.setattr(browser_ports, 'RESERVED_PORTS', (busy, free))
    try:
        with pytest.raises(RuntimeError, match='listener ports are unavailable'):
            browser_ports.reserve_pair()
        # A partial allocation is released when the second port is unavailable.
        probe = socket.socket()
        try:
            probe.bind(('127.0.0.1', free))
        finally:
            probe.close()
    finally:
        occupied.close()


def test_reserved_inventory_contains_only_chrome_restricted_ports():
    # Independent copy of kRestrictedPorts, Chromium 154.0.8037.58 net/base/port_util.cc.
    restricted = {
        0, 1, 7, 9, 11, 13, 15, 17, 19, 20, 21, 22, 23, 25, 37, 42, 43, 53,
        69, 77, 79, 87, 95, 101, 102, 103, 104, 109, 110, 111, 113, 115, 117,
        119, 123, 135, 137, 139, 143, 161, 179, 389, 427, 465, 512, 513, 514,
        515, 526, 530, 531, 532, 540, 548, 554, 556, 563, 587, 601, 636, 989,
        990, 993, 995, 1719, 1720, 1723, 2049, 3659, 4045, 5060, 5061, 6000,
        6566, 6665, 6666, 6667, 6668, 6669, 6697, 10080,
    }
    assert isinstance(browser_ports.RESERVED_PORTS, tuple)
    assert len(set(browser_ports.RESERVED_PORTS)) == len(browser_ports.RESERVED_PORTS)
    assert set(browser_ports.RESERVED_PORTS) <= restricted
    assert all(port >= 1024 for port in browser_ports.RESERVED_PORTS)
    assert len(browser_ports.RESERVED_PORTS) // 2 >= 8


def test_reservation_skips_busy_ports(monkeypatch):
    occupied = socket.socket()
    occupied.bind(('127.0.0.1', 0))
    try:
        monkeypatch.setattr(browser_ports, 'RESERVED_PORTS', (occupied.getsockname()[1], 0, 0))
        first, second = browser_ports.reserve_pair()
        try:
            assert len({occupied.getsockname()[1], first.getsockname()[1], second.getsockname()[1]}) == 3
        finally:
            first.close()
            second.close()
    finally:
        occupied.close()


def test_ports_closed_browsers_left_waiting_are_taken_only_when_too_few_are_free(monkeypatch):
    waiting = (waiting_port(), waiting_port())
    free = _free_port_pair()
    monkeypatch.setattr(browser_ports, 'RESERVED_PORTS', (*waiting, *free))
    pairs = []
    try:
        for expected in (free, waiting):
            pairs.append(browser_ports.reserve_pair())
            assert tuple(listener.getsockname()[1] for listener in pairs[-1]) == expected
        # Every port is held now, and a held one is never given out again. The server log says so by name.
        with pytest.raises(RuntimeError, match='listener ports are unavailable') as failure:
            browser_ports.reserve_pair()
        assert browser_orphan.startup_message(failure.value) == browser_ports.PORTS_UNAVAILABLE
    finally:
        for listener in (listener for pair in pairs for listener in pair):
            listener.close()


@pytest.mark.parametrize('address', ['0.0.0.0', '::'])
def test_a_port_another_program_has_on_every_address_is_not_taken(monkeypatch, address):
    with socket.create_server((address, 0), family=socket.AF_INET6 if address == '::' else socket.AF_INET,
                              dualstack_ipv6=address == '::') as other:  # it sets SO_REUSEADDR, as most servers do
        monkeypatch.setattr(browser_ports, 'RESERVED_PORTS', (other.getsockname()[1], waiting_port()))
        with pytest.raises(RuntimeError, match='listener ports are unavailable'):
            browser_ports.reserve_pair()


@pytest.mark.parametrize('platform', ['linux', 'darwin'])
def test_normal_launch_flags_and_stealth_have_one_owner(tmp_path, monkeypatch, platform):
    monkeypatch.setattr(sys, 'platform', platform)
    monkeypatch.setenv('AGENT_BROWSER_ARGS', '--no-sandbox')
    argv = browser_chrome.chrome_argv('chrome', 39400, tmp_path, headless=True, ua='Fixture UA')
    assert argv[0] == 'chrome'
    assert '--remote-debugging-port=39400' in argv
    assert '--remote-debugging-port=0' not in argv
    assert not any(arg.startswith('--remote-allow-origins') for arg in argv)
    assert not any(arg.startswith('--explicitly-allowed-ports') for arg in argv)
    assert '--use-mock-keychain' in argv and '--password-store=basic' in argv
    assert '--disable-background-networking' in argv and '--no-first-run' in argv
    assert f'--user-data-dir={tmp_path}' in argv
    assert '--headless=new' in argv
    assert ('--no-sandbox' in argv) is (platform == 'darwin')
    assert '--disable-setuid-sandbox' not in argv
    assert '--user-agent=Fixture UA' in argv
    assert '--disable-blink-features=AutomationControlled' in argv


@pytest.mark.parametrize('override', [
    '--explicitly-allowed-ports=1719,1720', '-explicitly-allowed-ports=10080',
    '--explicitly-allowed-ports\n1719', '--remote-allow-origins=*',
    '-remote-allow-origins=http://localhost', '--remote-allow-origins *',
    '--remote-debugging-port=9222', '-remote-debugging-port=0',
    '--remote-debugging-port\n9222', '--remote-debugging-port 9222',
    '--remote-debugging-address=0.0.0.0', '-remote-debugging-address=::',
    '--remote-debugging-address\n0.0.0.0', '--remote-debugging-address 0.0.0.0',
    '--user-data-dir=/fixture/profile', '-user-data-dir=/fixture/profile',
    '--user-data-dir\n/fixture/profile', '--user-data-dir /fixture/profile',
    '--no-sandbox\r--remote-debugging-port=9222',
    '--no-sandbox\v--user-data-dir=/fixture/profile',
    '--no-sandbox\f--remote-debugging-address=::',
    '--no-sandbox\u0085--explicitly-allowed-ports=10080',
    '--no-sandbox\u2028--remote-allow-origins=*',
])
async def test_protection_overrides_are_refused_before_spawn(tmp_path, monkeypatch, override):
    from host_access.browser_identity import BrowserIdentityError
    monkeypatch.setenv('AGENT_BROWSER_ARGS', '--no-sandbox\n' + override)
    monkeypatch.setattr(browser_launch, 'profile_root', lambda: tmp_path)
    monkeypatch.setattr(browser_ports, 'RESERVED_PORTS', _free_port_pair())
    spawn = AsyncMock()
    monkeypatch.setattr(asyncio, 'create_subprocess_exec', spawn)
    # Public admission rejects it even before pinning the binaries or creating a session.
    with pytest.raises(BrowserIdentityError, match='remove it from AGENT_BROWSER_ARGS'):
        browser_cli.check_local_mode(('open', 'about:blank'))
    # The actual producer also refuses it if an internal caller bypasses admission.
    with pytest.raises(BrowserIdentityError, match='remove it from AGENT_BROWSER_ARGS'):
        await browser_chrome.ChromeProcess.launch('fixture', profile=None, headless=True, ua=None,
                                                  record=(tmp_path, 'session123456'))
    spawn.assert_not_awaited()
    assert not list(tmp_path.iterdir())


def test_hard_floor_includes_static_network_and_socket_rules(tmp_path):
    policy = ProtectedHostPathPolicy(home=tmp_path / 'home', state_root=tmp_path / 'state')
    floor = policy.hard_floor_sandbox_rules()
    for port in browser_ports.RESERVED_PORTS:
        assert f'(deny network-outbound (remote tcp "*:{port}"))' in floor
        assert f'(deny network-bind (local tcp "*:{port}"))' in floor
    assert str(browser_ports.SOCKET_ROOT) in floor
    assert 'remote unix-socket' in floor


@pytest.mark.parametrize('reported', [None, 0, 45000])
async def test_stream_fallback_or_missing_status_is_refused(reported):
    runtime = BrowserRuntime(BrowserSessionRecord('thread', 'session'))
    runtime.chrome = SimpleNamespace(stream_port=39401)
    runtime.record = replace(runtime.record, binding=SimpleNamespace(pid=os.getpid()))
    owner = SimpleNamespace(_session_argv=lambda *_: (), _invoke=AsyncMock(return_value=
        browser_cli.CommandResult(0, json.dumps({'data': {'port': reported}}), '')))
    with pytest.raises(RuntimeError, match='reserved listener'):
        await browser_session_launch.verify_stream(owner, runtime)


async def test_close_reaps_owned_group_and_removes_only_temporary_profile(tmp_path):
    profile = tmp_path / 'temporary'
    profile.mkdir()
    process = await asyncio.create_subprocess_exec(sys.executable, '-c', 'import time; time.sleep(60)',
                                                  start_new_session=True)
    owned = browser_chrome.ChromeProcess(process, 39400, 39401, None, profile)
    try:
        await owned.close()
        assert process.returncode is not None
        with pytest.raises(ProcessLookupError):
            os.killpg(process.pid, 0)
        assert not profile.exists()
        assert owned.closed
        await owned.close()  # The owning handle remains retry-safe after success.
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()


async def test_linux_saved_profile_falls_back_with_agent_notice(synthetic_browser, monkeypatch):
    fake = synthetic_browser
    monkeypatch.setattr(browser_session_launch.sys, 'platform', 'linux')
    monkeypatch.setattr(browser_launch, '_owner_key', lambda _: 'fixture-owner')
    rendered = await fake.owner.run('linux', ['open', 'about:blank'])
    record = fake.owner._sessions['linux'].record
    assert record.profile is None and record.copy_of is None
    assert "Saved sign-in isn't available on Linux. This browser starts signed out and forgets sign-ins when it closes." in rendered
    assert not fake.chrome_calls  # Linux keeps dev's native-owned ephemeral launch.
    assert all('--cdp' not in call and '--profile' not in call for call in fake.calls)
    assert "Saved sign-in isn't available on Linux" not in await fake.owner.run('linux', ['snapshot'])
    from host_access.processes import ProcessOwner
    from tools import browser_runtime
    from tools.browser import BrowserOpenTool
    process_owner = ProcessOwner.__new__(ProcessOwner)
    process_owner._browser_owner = fake.owner
    monkeypatch.setattr(browser_runtime, 'PROCESS_OWNER', process_owner)
    monkeypatch.setattr(browser_runtime, '_check_installed', lambda: None)
    opened = await BrowserOpenTool().execute('https://example.com', wait_for_load=False, _thread_id='native-linux')
    assert "Saved sign-in isn't available on Linux" in opened
    await fake.owner.shutdown()


@pytest.mark.parametrize('saved', [False, True])
async def test_stream_mismatch_closes_daemon_and_chrome_before_reuse(synthetic_browser, monkeypatch, saved):
    from host_access.browser_session_state import BrowserSessionError
    fake = synthetic_browser
    monkeypatch.setattr(browser_launch, '_owner_key', lambda _: 'owner' if saved else None)
    handles = []
    original = browser_session_launch.start_chrome

    async def start(owner, runtime):
        try:
            await original(owner, runtime)
        finally:
            if runtime.chrome is not None:
                handles.append(runtime.chrome)

    monkeypatch.setattr(browser_session_launch, 'start_chrome', start)
    monkeypatch.setattr(browser_session_launch, 'verify_stream', AsyncMock(side_effect=RuntimeError('stream mismatch')))
    with pytest.raises(BrowserSessionError, match='startup failed'):
        await fake.owner.run('thread', ['open', 'about:blank'])
    assert fake.owner.live_count() == 0
    assert handles and handles[0].close.await_count == 1
    assert all(child.poll() is not None for child in fake.all_children)


async def test_cancellation_during_spawn_reaps_the_eventual_owned_child(tmp_path, monkeypatch):
    monkeypatch.setattr(browser_launch, 'profile_root', lambda: tmp_path)
    monkeypatch.setattr(browser_ports, 'RESERVED_PORTS', _free_port_pair())
    actual_spawn = asyncio.create_subprocess_exec
    created, release = asyncio.Event(), asyncio.Event()
    children = []

    async def delayed_spawn(*args, **kwargs):
        child = await actual_spawn(sys.executable, '-c', 'import time; time.sleep(60)', start_new_session=True)
        children.append(child)
        created.set()
        await release.wait()
        return child

    monkeypatch.setattr(asyncio, 'create_subprocess_exec', delayed_spawn)
    task = asyncio.create_task(browser_chrome.ChromeProcess.launch(
        'fixture', profile=None, headless=True, ua=None, record=(tmp_path, 'session123456')))
    try:
        await asyncio.wait_for(created.wait(), 5)
        task.cancel()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert children[0].returncode is not None
        assert not list(tmp_path.iterdir())
    finally:
        release.set()
        for child in children:
            if child.returncode is None:
                child.kill()
                await child.wait()


def test_a_foreign_listener_is_not_accepted(monkeypatch):
    listener = SimpleNamespace(status='LISTEN', laddr=SimpleNamespace(ip='127.0.0.1', port=39401))
    monkeypatch.setattr(browser_chrome.psutil, 'Process', lambda _: SimpleNamespace(net_connections=lambda **_: [listener]))
    with pytest.raises(RuntimeError, match='ownership'):
        browser_chrome.require_listener(123, 39400)


async def test_failed_chrome_start_releases_ports_and_temporary_profile(tmp_path, monkeypatch):
    monkeypatch.setattr(browser_launch, 'profile_root', lambda: tmp_path)
    monkeypatch.setattr(browser_ports, 'RESERVED_PORTS', _free_port_pair())
    monkeypatch.setattr(asyncio, 'create_subprocess_exec', AsyncMock(side_effect=OSError('fixture spawn failure')))
    before = set(tmp_path.iterdir())
    with pytest.raises(OSError, match='fixture spawn failure'):
        await browser_chrome.ChromeProcess.launch('missing-chrome', profile=None, headless=True, ua=None,
                                                  record=(tmp_path, 'session123456'))
    assert set(tmp_path.iterdir()) == before
    first, second = browser_ports.reserve_pair()
    try:
        assert first.getsockname()[1] != second.getsockname()[1]
    finally:
        first.close()
        second.close()


RECORDED_SESSION = 'session123456'


def _free_port_pair():
    """Two loopback ports this sandbox will let the test hold, standing in for the inventory."""
    # Both are held at once: a port let go before the second is asked for could be given out again.
    with socket.socket() as first, socket.socket() as second:
        for probe in (first, second):
            probe.bind(('127.0.0.1', 0))
        return first.getsockname()[1], second.getsockname()[1]


def _start_chrome_with(tmp_path, monkeypatch, code, listener):
    """Drive the real start_chrome launch with a stand-in child running `code`."""
    sockets = tmp_path / 'sockets'
    sockets.mkdir(mode=0o700)
    children = []
    actual_spawn = asyncio.create_subprocess_exec

    async def fixture_spawn(*_argv, **kwargs):
        child = await actual_spawn(sys.executable, '-c', code, **kwargs)
        children.append(child)
        return child

    monkeypatch.setattr(browser_launch, 'profile_root', lambda: tmp_path)
    monkeypatch.setattr(browser_ports, 'RESERVED_PORTS', _free_port_pair())
    monkeypatch.setattr(browser_session_launch.sys, 'platform', 'darwin')
    monkeypatch.setattr(browser_download, 'is_private_download', lambda _: True)
    monkeypatch.setattr(asyncio, 'create_subprocess_exec', fixture_spawn)
    monkeypatch.setattr(browser_chrome, 'require_listener', listener)
    runtime = BrowserRuntime(BrowserSessionRecord('thread', RECORDED_SESSION))
    owner = SimpleNamespace(_chrome='chrome', _user_agent=None, socket_dir=sockets, _sessions={},
                            _invoke=AsyncMock(), _session_argv=lambda *_: (), _observe_attempt=AsyncMock())
    return browser_session_launch.start_chrome(owner, runtime), children, sockets / f'{RECORDED_SESSION}.chrome'


async def _reap(children):
    for child in children:
        if child.returncode is None:
            child.kill()
            await child.wait()


async def test_a_child_is_recorded_before_the_launch_waits(tmp_path, monkeypatch):
    """A backend that dies after the spawn must leave the trace the startup sweep reads.

    The record used to be written only once the launch had returned, which is up to ten seconds
    later, while it waits for the listener and asks the endpoint who it is.
    """
    seen = []

    def fixture_listener(_pid, _port):
        seen.append(record.exists())
        raise AssertionError('fixture: the launch stops at the listener check')

    start, children, record = _start_chrome_with(tmp_path, monkeypatch, 'import time; time.sleep(60)',
                                                 fixture_listener)
    try:
        with pytest.raises(AssertionError, match='fixture'):
            await start
    finally:
        await _reap(children)
    assert seen == [True]


def test_an_unreaped_chrome_is_not_recorded(tmp_path):
    child = subprocess.Popen([sys.executable, '-c', 'raise SystemExit(3)'])
    try:
        # Thirty local child exits reached zombie in at most 0.135s; allow 5s for CI.
        for _ in range(500):
            if psutil.Process(child.pid).status() == psutil.STATUS_ZOMBIE:
                break
            time.sleep(0.01)
        else:
            pytest.fail('fixture child did not become a zombie')
        chrome = SimpleNamespace(process=child, temporary_profile=tmp_path)
        with pytest.raises(BrowserPidAbsent):
            browser_owner_lock.record_launched_chrome(tmp_path, 'test-session', chrome, None)
        assert not (tmp_path / 'test-session.chrome').exists()
    finally:
        child.wait(timeout=5)


@pytest.mark.parametrize('status', ['dead', 'terminated'])
def test_dead_chrome_is_not_recorded(tmp_path, monkeypatch, status):
    process = SimpleNamespace(status=lambda: status)
    monkeypatch.setattr(browser_owner_lock.identity, 'process_for_identity', lambda _pid: process)
    monkeypatch.setattr(browser_owner_lock.identity, 'process_start_time', lambda _process: 1.0)
    chrome = SimpleNamespace(process=SimpleNamespace(pid=42), temporary_profile=tmp_path)
    with pytest.raises(BrowserPidAbsent):
        browser_owner_lock.record_launched_chrome(tmp_path, 'test-session', chrome, None)
    assert not (tmp_path / 'test-session.chrome').exists()


def test_inaccessible_chrome_is_not_recorded(tmp_path, monkeypatch):
    def denied():
        raise psutil.AccessDenied(pid=42)

    process = SimpleNamespace(status=denied)
    monkeypatch.setattr(browser_owner_lock.identity, 'process_for_identity', lambda _pid: process)
    monkeypatch.setattr(browser_owner_lock.identity, 'process_start_time', lambda _process: 1.0)
    chrome = SimpleNamespace(process=SimpleNamespace(pid=42), temporary_profile=tmp_path)
    with pytest.raises(browser_owner_lock.identity.BrowserIdentityError):
        browser_owner_lock.record_launched_chrome(tmp_path, 'test-session', chrome, None)
    assert not (tmp_path / 'test-session.chrome').exists()


@pytest.mark.parametrize(('code', 'status'), [
    ('raise SystemExit(3)', 3),
    ('import os, signal; os.kill(os.getpid(), signal.SIGKILL)', -9),
], ids=['exits', 'killed'])
async def test_a_chrome_that_ends_while_starting_leaves_its_exit_status_in_the_log(
        tmp_path, monkeypatch, caplog, code, status):
    def until_reaped(pid, _port):
        for _ in range(500):  # a hang guard: the stand-in child ends by itself
            if not psutil.pid_exists(pid):
                break
            time.sleep(0.01)
        raise psutil.NoSuchProcess(pid)

    monkeypatch.setattr(browser_owner_lock, 'record_launched_chrome', lambda *_: None)
    start, children, _record = _start_chrome_with(tmp_path, monkeypatch, code, until_reaped)
    try:
        with pytest.raises(RuntimeError, match=browser_chrome.CHROME_EXITED):
            await start
    finally:
        await _reap(children)
    assert _exit_statuses(caplog) == [f'managed Chrome ended while starting (exit status {status})']


def _exit_statuses(caplog):
    return [item.getMessage() for item in caplog.records if item.name == browser_chrome.__name__]


async def test_a_chrome_gone_before_its_record_reports_that_it_exited(tmp_path, monkeypatch, caplog):
    """A Chrome that exits at once (a locked profile, bad flags) keeps its known startup cause.

    Recording runs before the exit check, so the child can already be gone when its record is
    written. That must still read as CHROME_EXITED, the message the service log is allowed to show.
    """
    from host_access.browser_orphan import startup_message
    start, children, record = _start_chrome_with(
        tmp_path, monkeypatch, 'raise SystemExit(3)',
        lambda *_: pytest.fail('a Chrome that exited never reaches the listener check'))
    actual_record = browser_owner_lock.record_launched_chrome

    def record_after_exit(*args):
        # Thirty local asyncio child exits were reaped in at most 0.119s;
        # allow 5s for CI while holding the record step for the watcher.
        for _ in range(500):
            try:
                psutil.Process(children[0].pid)
            except psutil.NoSuchProcess:
                break
            time.sleep(0.01)
        else:
            pytest.fail('fixture child did not exit')
        actual_record(*args)

    monkeypatch.setattr(browser_owner_lock, 'record_launched_chrome', record_after_exit)
    try:
        with pytest.raises(RuntimeError) as failure:
            await start
    finally:
        await _reap(children)
    assert str(failure.value) == browser_chrome.CHROME_EXITED
    assert startup_message(failure.value) == browser_chrome.CHROME_EXITED
    assert _exit_statuses(caplog) == ['managed Chrome ended while starting (exit status 3)']
    assert not record.exists()
