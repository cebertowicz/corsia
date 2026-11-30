"""Saved-profile recovery never signals another browser."""
import logging
import os
import socket
import subprocess
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import psutil
import pytest

from host_access import browser_chrome, browser_download, browser_orphan, browser_owner_lock, browser_session_launch, group_probe, processes
from host_access.browser_session_state import BrowserRuntime, BrowserSessionRecord, BrowserSessionError
from host_access.browser_sessions import BrowserSessionOwner


class Process:
    def __init__(self, pid, profile, ppid=1, headless=True):
        self.pid, self.profile, self.parent, self.headless = pid, profile, ppid, headless
        self.birth = 123.0

    def ppid(self):
        return self.parent

    def name(self):
        return 'Google Chrome'

    def cmdline(self):
        return ['/Applications/Google Chrome', f'--user-data-dir={self.profile}', *(['--headless=new'] if self.headless else [])]

    def uids(self):
        return SimpleNamespace(real=os.getuid())

    def create_time(self):
        return self.birth

    def is_running(self):
        return True


def hold(monkeypatch, tmp_path, *processes, host=None):
    """A profile whose SingletonLock names the first process, as Chrome writes it: `<host>-<pid>`."""
    profile = tmp_path / 'profile'
    profile.mkdir(exist_ok=True)
    (profile / 'SingletonLock').symlink_to(f'{host or socket.gethostname()}-{processes[0].pid}')
    by_pid = {process.pid: process for process in processes}
    for process in processes:
        process.profile = str(profile)

    def lookup(pid):
        if pid not in by_pid:
            raise browser_orphan.identity.BrowserPidAbsent
        return by_pid[pid]
    monkeypatch.setattr(browser_orphan.identity, 'process_for_identity', lookup)
    monkeypatch.setattr(psutil, 'process_iter', Mock(side_effect=AssertionError('scanned every process')))
    return str(profile)


async def test_sweep_closes_orphan_then_starts_and_preserves_other_holders(monkeypatch, caplog, tmp_path):
    other = Process(13, '/saved/profile-other')
    orphan = Process(11, '')
    profile = hold(monkeypatch, tmp_path, orphan, other)
    events = []
    monkeypatch.setattr(os, 'getpgid', lambda pid: pid)
    def stop(pid, still_ours, *, on_signal, ignore_zombie_leader):
        assert ignore_zombie_leader is True
        assert still_ours() is True
        on_signal()
        events.append(('closed', pid))
        return 'stopped'
    monkeypatch.setattr(processes, 'stop_orphan_group', stop)
    monkeypatch.setattr(browser_session_launch.sys, 'platform', 'darwin')
    monkeypatch.setattr(browser_download, 'is_private_download', lambda _: True)
    chrome = SimpleNamespace(process=SimpleNamespace(pid=99), closed=False, release_stream=Mock())
    async def launch(*args, **kwargs):
        events.append(('launched', kwargs['profile'], kwargs['record']))
        return chrome
    monkeypatch.setattr(browser_chrome.ChromeProcess, 'launch', launch)
    monkeypatch.setattr(browser_session_launch, 'apply_kept_signins', AsyncMock())
    monkeypatch.setattr(browser_session_launch, 'verify_stream', AsyncMock())
    record = Mock()
    monkeypatch.setattr(browser_owner_lock, 'record_launched_chrome', record)
    runtime = BrowserRuntime(BrowserSessionRecord('new', 'session', profile=profile))
    owned = SimpleNamespace(chrome=SimpleNamespace(process=SimpleNamespace(pid=12), closed=False))
    owner = SimpleNamespace(_chrome='chrome', _user_agent=None, socket_dir=tmp_path,
                            _sessions={'new': runtime, 'owned': owned},
                            _invoke=AsyncMock(), _session_argv=lambda *_: (), _observe_attempt=AsyncMock())
    with caplog.at_level('INFO'):
        await browser_session_launch.start_chrome(owner, runtime)
    # The launch is handed where to record, and records at its spawn; nothing writes one later.
    assert events == [('closed', 11), ('launched', profile, (tmp_path, 'session'))]
    record.assert_not_called()
    assert 'pid=11 profile=profile' in caplog.text and profile not in caplog.text


@pytest.mark.parametrize('parent,owned', [(1, frozenset({12})), (999, frozenset()), (1, frozenset())])
def test_live_or_unowned_holder_is_not_touched(monkeypatch, tmp_path, parent, owned):
    process = Process(12, '', ppid=parent)
    profile = hold(monkeypatch, tmp_path, process)
    monkeypatch.setattr(os, 'getpgid', lambda pid: 200 if not owned and parent == 1 else pid)
    stop = Mock()
    monkeypatch.setattr(processes, 'stop_orphan_group', stop)
    with pytest.raises(browser_orphan.BrowserProfileInUse, match='process 12'):
        browser_orphan.close_orphans(profile, owned)
    stop.assert_not_called()


def test_other_users_chrome_is_not_touched(monkeypatch, tmp_path):
    process = Process(12, '')
    monkeypatch.setattr(process, 'uids', lambda: SimpleNamespace(real=os.getuid() + 1))
    profile = hold(monkeypatch, tmp_path, process)
    monkeypatch.setattr(os, 'getpgid', lambda pid: pid)
    stop = Mock()
    monkeypatch.setattr(processes, 'stop_orphan_group', stop)
    with pytest.raises(browser_orphan.BrowserProfileInUse, match='process 12'):
        browser_orphan.close_orphans(profile, frozenset())
    stop.assert_not_called()


def test_headed_orphan_left_for_person(monkeypatch, tmp_path):
    profile = hold(monkeypatch, tmp_path, Process(12, '', headless=False))
    monkeypatch.setattr(os, 'getpgid', lambda pid: pid)
    stop = Mock()
    monkeypatch.setattr(processes, 'stop_orphan_group', stop)
    with pytest.raises(browser_orphan.BrowserProfileInUse, match='Please close that window'):
        browser_orphan.close_orphans(profile, frozenset())
    stop.assert_not_called()


@pytest.mark.parametrize('changed', ['birth', 'parent'])
def test_changed_identity_is_refused_before_signal(monkeypatch, tmp_path, changed):
    process = Process(12, '')
    profile = hold(monkeypatch, tmp_path, process)
    monkeypatch.setattr(os, 'getpgid', lambda pid: pid)
    monkeypatch.setattr(processes, '_group_pids', lambda *_, **__: (12,))
    signals = Mock()
    monkeypatch.setattr(os, 'killpg', signals)
    original = processes.stop_orphan_group
    def change_then_stop(*args, **kwargs):
        setattr(process, changed, 999)
        return original(*args, **kwargs)
    monkeypatch.setattr(processes, 'stop_orphan_group', change_then_stop)
    with pytest.raises(browser_orphan.BrowserProfileInUse, match='process 12'):
        browser_orphan.close_orphans(profile, frozenset())
    signals.assert_not_called()


def test_reused_pid_uses_fresh_process_identity(monkeypatch, tmp_path):
    original = Process(12, '')
    profile = hold(monkeypatch, tmp_path, original)
    replacement = Process(12, profile)
    replacement.birth = 999.0
    monkeypatch.setattr(os, 'getpgid', lambda pid: pid)
    monkeypatch.setattr(processes, '_group_pids', lambda *_, **__: (12,))
    real_stop = processes.stop_orphan_group
    def stop(pid, still_ours, **kwargs):
        monkeypatch.setattr(browser_orphan.identity, 'process_for_identity', lambda _: replacement)
        return real_stop(pid, still_ours, **kwargs)
    monkeypatch.setattr(processes, 'stop_orphan_group', stop)
    signals = Mock()
    monkeypatch.setattr(os, 'killpg', signals)
    with pytest.raises(browser_orphan.BrowserProfileInUse, match='process 12'):
        browser_orphan.close_orphans(profile, frozenset())
    signals.assert_not_called()


@pytest.mark.parametrize('method', ['uids', 'create_time', 'name', 'ppid', 'is_running'])
def test_access_denied_on_an_identity_read_is_not_checked(monkeypatch, tmp_path, method):
    process = Process(12, '')
    monkeypatch.setattr(process, method, Mock(side_effect=psutil.AccessDenied(12)))
    profile = hold(monkeypatch, tmp_path, process)
    monkeypatch.setattr(os, 'getpgid', lambda pid: pid)
    stop = Mock()
    monkeypatch.setattr(processes, 'stop_orphan_group', stop)
    with pytest.raises(browser_orphan.BrowserProfileInUse, match='process 12'):
        browser_orphan.close_orphans(profile, frozenset())
    stop.assert_not_called()


def test_denied_process_group_read_is_not_checked(monkeypatch, tmp_path):
    profile = hold(monkeypatch, tmp_path, Process(12, ''))
    monkeypatch.setattr(os, 'getpgid', Mock(side_effect=PermissionError()))
    with pytest.raises(browser_orphan.BrowserProfileInUse, match='process 12'):
        browser_orphan.close_orphans(profile, frozenset())


def test_denied_identity_lookup_is_not_checked(monkeypatch, tmp_path):
    profile = hold(monkeypatch, tmp_path, Process(12, ''))
    monkeypatch.setattr(browser_orphan.identity, 'process_for_identity',
                        Mock(side_effect=browser_orphan.identity.BrowserIdentityError('denied')))
    with pytest.raises(browser_orphan.BrowserProfileInUse, match='process 12'):
        browser_orphan.close_orphans(profile, frozenset())


def sandbox(monkeypatch, process):
    """The agent-shell envelope: every other process's arguments and environment are refused."""
    def refused(*_):
        raise psutil.AccessDenied(process.pid)
    monkeypatch.setattr(process, 'cmdline', refused, raising=False)
    monkeypatch.setattr(process, 'environ', refused, raising=False)
    monkeypatch.setattr(psutil.Process, 'cmdline', refused)
    monkeypatch.setattr(psutil.Process, 'environ', refused)


def test_refused_arguments_are_not_checked_never_clean_or_guessed(monkeypatch, tmp_path):
    process = Process(12, '')
    profile = hold(monkeypatch, tmp_path, process)
    sandbox(monkeypatch, process)
    monkeypatch.setattr(os, 'getpgid', lambda pid: pid)
    stop = Mock()
    monkeypatch.setattr(processes, 'stop_orphan_group', stop)
    with pytest.raises(browser_orphan.BrowserProfileInUse, match='process 12'):
        browser_orphan.close_orphans(profile, frozenset())
    stop.assert_not_called()
    assert browser_orphan._chrome_is_ours(12, process.birth, profile) is None


def test_no_lock_is_clean(monkeypatch, tmp_path):
    monkeypatch.setattr(psutil, 'process_iter', Mock(side_effect=AssertionError('scanned')))
    monkeypatch.setattr(browser_orphan.identity, 'process_for_identity', Mock(side_effect=AssertionError('read')))
    browser_orphan.close_orphans(str(tmp_path), frozenset())


@pytest.mark.parametrize('stale', ['dead', 'other_host', 'zombie'])
def test_stale_lock_is_clean(monkeypatch, tmp_path, stale):
    process = Process(12, '')
    profile = hold(monkeypatch, tmp_path, process, host='another-host' if stale == 'other_host' else None)
    if stale == 'dead':
        monkeypatch.setattr(process, 'is_running', lambda: False)
    if stale == 'zombie':
        monkeypatch.setattr(process, 'create_time', Mock(side_effect=psutil.ZombieProcess(12)))
    stop = Mock()
    monkeypatch.setattr(processes, 'stop_orphan_group', stop)
    browser_orphan.close_orphans(profile, frozenset())
    stop.assert_not_called()


@pytest.mark.parametrize('name', ['sleep', 'Google Chrome Helper'])
def test_lock_pid_that_is_not_the_browser_is_not_checked(monkeypatch, tmp_path, name):
    process = Process(12, '')
    monkeypatch.setattr(process, 'name', lambda: name)
    profile = hold(monkeypatch, tmp_path, process)
    monkeypatch.setattr(os, 'getpgid', lambda pid: pid)
    stop = Mock()
    monkeypatch.setattr(processes, 'stop_orphan_group', stop)
    with pytest.raises(browser_orphan.BrowserProfileInUse, match='process 12'):
        browser_orphan.close_orphans(profile, frozenset())
    stop.assert_not_called()


@pytest.mark.parametrize('target', ['garbage', 'host-', 'host-12x', '-12'])
def test_uninterpretable_lock_is_not_checked(tmp_path, target):
    (tmp_path / 'SingletonLock').symlink_to(target)
    with pytest.raises(browser_orphan.BrowserProfileInUse, match='could not check'):
        browser_orphan.close_orphans(str(tmp_path), frozenset())


def test_unreadable_lock_is_not_checked(tmp_path):
    (tmp_path / 'SingletonLock').write_text('not a symlink')
    with pytest.raises(browser_orphan.BrowserProfileInUse, match='could not check'):
        browser_orphan.close_orphans(str(tmp_path), frozenset())


@pytest.mark.parametrize('headless', [True, False])
def test_arguments_never_reach_logs_or_exceptions(monkeypatch, tmp_path, caplog, headless):
    canary = 'canary-value-9f3a'
    process = Process(12, '', headless=headless)
    profile = hold(monkeypatch, tmp_path, process)
    plain = process.cmdline
    monkeypatch.setattr(process, 'cmdline', lambda: [*plain(), f'--auth={canary}'])
    monkeypatch.setattr(os, 'getpgid', lambda pid: pid)
    monkeypatch.setattr(processes, 'stop_orphan_group',
                        lambda pid, check, *, on_signal, **_: (check(), on_signal(), 'stopped')[2])
    with caplog.at_level(logging.DEBUG):
        try:
            browser_orphan.close_orphans(profile, frozenset())
        except browser_orphan.BrowserProfileInUse as error:
            assert canary not in str(error) and canary not in repr(error)
        sandbox(monkeypatch, process)
        with pytest.raises(browser_orphan.BrowserProfileInUse) as raised:
            browser_orphan.close_orphans(profile, frozenset())
        assert canary not in str(raised.value) and raised.value.__cause__ is None
        browser_orphan._chrome_is_ours(12, process.birth, profile)
    assert canary not in caplog.text and '--auth' not in caplog.text
    assert all(canary not in str(record.__dict__) for record in caplog.records)


def test_shared_stop_closes_real_process_group():
    child = subprocess.Popen(['sleep', '30'], start_new_session=True)
    reaper = threading.Thread(target=child.wait, daemon=True)
    reaper.start()
    try:
        assert processes.stop_orphan_group(child.pid, lambda: True) == 'stopped'
    finally:
        if child.poll() is None:
            child.kill()
        reaper.join(timeout=5)


def test_all_zombie_eperm_probe_is_gone(monkeypatch):
    leader = SimpleNamespace(pid=123, status=lambda: psutil.STATUS_ZOMBIE)
    zombie = SimpleNamespace(pid=124, status=lambda: psutil.STATUS_ZOMBIE)
    monkeypatch.setattr(os, 'killpg', Mock(side_effect=PermissionError()))
    monkeypatch.setattr(os, 'getpgid', lambda _: 123)
    monkeypatch.setattr(psutil, 'Process', lambda _: leader)
    monkeypatch.setattr(psutil, 'process_iter', lambda *_: [leader, zombie])
    assert group_probe.group_pids(123) == (123,)  # Existing managed owner must reap its leader.
    assert group_probe.group_pids(123, ignore_zombie_leader=True) == ()
    assert processes.stop_orphan_group(123, lambda: True, ignore_zombie_leader=True) == 'already_gone'
    zombie.status = lambda: psutil.STATUS_RUNNING
    assert group_probe.group_pids(123, ignore_zombie_leader=True) == (123,)


def test_unknown_startup_details_are_not_logged():
    assert browser_orphan.startup_message(RuntimeError('https://example.test/private')) == 'details withheld'
    for message in browser_orphan._SAFE_STARTUP_MESSAGES:
        assert browser_orphan.startup_message(RuntimeError(message)) == message


async def test_linux_launch_does_not_scan(monkeypatch):
    monkeypatch.setattr(browser_session_launch.sys, 'platform', 'linux')
    monkeypatch.setattr(browser_orphan, 'close_orphans', Mock(side_effect=AssertionError('scanned')))
    await browser_session_launch.start_chrome(SimpleNamespace(), SimpleNamespace())


@pytest.mark.parametrize('failure,message', [
    (RuntimeError(browser_chrome.CHROME_EXITED), 'managed browser startup failed; its processes were closed'),
    (browser_orphan.BrowserProfileInUse(12), 'process 12'),
])
async def test_launch_failure_warns_and_preserves_user_message(monkeypatch, caplog, failure, message):
    owner = BrowserSessionOwner(namespace='corsia-test')
    runtime = BrowserRuntime(BrowserSessionRecord('thread', 'session'))
    owner._sessions['thread'] = runtime
    monkeypatch.setattr(owner, '_observe', AsyncMock(return_value=SimpleNamespace(alive=False, artifacts_absent=True)))
    monkeypatch.setattr(owner, '_close_one', AsyncMock(return_value=None))
    monkeypatch.setattr(browser_session_launch, 'start_chrome', AsyncMock(side_effect=failure))
    with pytest.raises(BrowserSessionError, match=message):
        await owner._run_admitted(runtime, ['snapshot'], lease_id=None, timeout=1)
    assert f'{type(failure).__name__}: {failure}' in caplog.text
