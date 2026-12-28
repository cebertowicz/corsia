"""Saved-profile recovery never signals another browser."""
import logging
import os
import signal
import socket
import subprocess
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import psutil
import pytest

from host_access import browser_chrome, browser_download, browser_own_address, browser_orphan, browser_owner_lock, browser_session_launch, group_probe, processes
from host_access.browser_session_state import BrowserRuntime, BrowserSessionRecord, BrowserSessionError
from host_access.browser_sessions import BrowserSessionOwner


class Process:
    def __init__(self, pid, profile, ppid=1, headless=True):
        self.pid, self.profile, self.parent, self.headless = pid, profile, ppid, headless
        self.birth = 123.0

    def ppid(self):
        return self.parent

    def name(self):
        raise AssertionError('name() can read the arguments of an unverified pid')

    def exe(self):
        return '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome'

    def cmdline(self):
        return ['/Applications/Google Chrome', f'--user-data-dir={self.profile}', *(['--headless=new'] if self.headless else [])]

    def uids(self):
        return SimpleNamespace(real=os.getuid())

    def create_time(self, monotonic=False):
        return self.birth

    @property
    def _proc(self):
        # What psutil reads the unadjusted start time from; the identity helpers reach it directly.
        return SimpleNamespace(create_time=self.create_time)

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
    chrome = SimpleNamespace(process=SimpleNamespace(pid=99), closed=False, release_stream=Mock(),
                             endpoint='ws://127.0.0.1:39400/devtools/browser/fixture')
    async def launch(*args, **kwargs):
        events.append(('launched', kwargs['profile'], kwargs['record']))
        return chrome
    monkeypatch.setattr(browser_chrome.ChromeProcess, 'launch', launch)
    monkeypatch.setattr(browser_session_launch, 'apply_kept_signins', AsyncMock())
    monkeypatch.setattr(browser_session_launch, 'verify_stream', AsyncMock())
    monkeypatch.setattr(browser_own_address, 'clear_serving_storage', AsyncMock())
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


@pytest.mark.parametrize('method', ['uids', 'create_time', 'exe', 'ppid', 'is_running'])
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


@pytest.mark.parametrize('method', ['uids', 'create_time', 'exe', 'ppid', 'is_running', 'cmdline'])
def test_system_error_on_an_identity_read_is_not_checked_never_clean(monkeypatch, tmp_path, method):
    """A process that exits mid-read (psutil SystemError) is an unknown read: not checked, never clean."""
    process = Process(12, '')
    monkeypatch.setattr(process, method, Mock(side_effect=SystemError('process exited mid-read')))
    profile = hold(monkeypatch, tmp_path, process)
    monkeypatch.setattr(os, 'getpgid', lambda pid: pid)
    stop = Mock()
    monkeypatch.setattr(processes, 'stop_orphan_group', stop)
    with pytest.raises(browser_orphan.BrowserProfileInUse, match='process 12'):
        browser_orphan.close_orphans(profile, frozenset())
    stop.assert_not_called()
    if method == 'cmdline':
        assert browser_orphan._headless_mode(process, profile) == browser_orphan._REFUSED
    assert browser_orphan._chrome_is_ours(12, process.birth, profile) is None


def test_sweep_skips_a_process_that_exits_mid_read_and_handles_the_others(monkeypatch, tmp_path):
    """One pid whose identity read raises SystemError is skipped; the sweep still settles the others."""
    root = tmp_path / 'sockets'
    root.mkdir()
    directory = root / 'owner-dir'
    directory.mkdir()
    directory.chmod(0o700)
    (directory / 'owner.lock').write_text('')
    (directory / 'session-aa.pid').write_text('21\n')  # exits mid-read
    (directory / 'session-bb.pid').write_text('22\n')  # a healthy daemon of this owner
    own = tmp_path / 'own'
    own.mkdir()
    dying = Process(21, '')
    monkeypatch.setattr(dying, 'create_time', Mock(side_effect=SystemError('process exited mid-read')))
    healthy = Process(22, '', ppid=1)
    monkeypatch.setattr(healthy, 'exe', lambda: '/usr/local/bin/agent-browser')
    monkeypatch.setattr(healthy, 'environ', lambda: {
        'AGENT_BROWSER_DAEMON': '1', 'AGENT_BROWSER_SESSION': 'session-bb',
        'AGENT_BROWSER_SOCKET_DIR': str(directory.resolve())}, raising=False)
    by_pid = {21: dying, 22: healthy}

    def lookup(pid):
        if pid not in by_pid:
            raise browser_orphan.identity.BrowserPidAbsent
        return by_pid[pid]
    monkeypatch.setattr(browser_orphan.identity, 'process_for_identity', lookup)
    monkeypatch.setattr(psutil, 'process_iter', Mock(side_effect=AssertionError('scanned every process')))
    monkeypatch.setattr(os, 'getpgid', lambda pid: pid)
    group = {22: (22,)}
    monkeypatch.setattr(processes, '_group_pids', lambda pgid, **_: group.get(pgid, ()))
    signals = []

    def killpg(pgid, selected):
        signals.append((pgid, selected))
        group.pop(pgid, None)
    monkeypatch.setattr(os, 'killpg', killpg)
    browser_orphan.close_dead_sessions(own, root=root)
    assert signals == [(22, signal.SIGTERM)]  # the healthy daemon was verified and stopped; pid 21 got no signal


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


@pytest.mark.parametrize('stale', ['dead', 'zombie', 'exe_zombie'])
def test_stale_lock_is_clean(monkeypatch, tmp_path, stale):
    process = Process(12, '')
    profile = hold(monkeypatch, tmp_path, process)
    if stale == 'dead':
        monkeypatch.setattr(process, 'is_running', lambda: False)
    if stale == 'zombie':
        monkeypatch.setattr(process, 'create_time', Mock(side_effect=psutil.ZombieProcess(12)))
    if stale == 'exe_zombie':
        monkeypatch.setattr(process, 'exe', Mock(side_effect=psutil.NoSuchProcess(12)))
    stop = Mock()
    monkeypatch.setattr(processes, 'stop_orphan_group', stop)
    browser_orphan.close_orphans(profile, frozenset())
    stop.assert_not_called()


@pytest.mark.parametrize('after', [3.0, 1.0])
def test_holder_started_after_the_lock_was_written_is_a_reused_pid(monkeypatch, tmp_path, after):
    process = Process(12, '', ppid=999)  # a refusal if it were the browser
    profile = hold(monkeypatch, tmp_path, process)
    written = os.lstat(os.path.join(profile, 'SingletonLock')).st_mtime
    process.birth = written + after
    monkeypatch.setattr(os, 'getpgid', lambda pid: pid)
    monkeypatch.setattr(process, 'exe', Mock(side_effect=AssertionError('exe read')))
    monkeypatch.setattr(process, 'cmdline', Mock(side_effect=AssertionError('argv read')))
    stop = Mock()
    monkeypatch.setattr(processes, 'stop_orphan_group', stop)
    if after > browser_orphan._LOCK_START_TOLERANCE:
        browser_orphan.close_orphans(profile, frozenset())
    else:  # inside the tolerance it is still treated as the lock's browser, so the identity reads decide
        with pytest.raises(AssertionError, match='exe read'):
            browser_orphan.close_orphans(profile, frozenset())
    stop.assert_not_called()


@pytest.mark.parametrize('executable', ['/bin/sleep', '/Applications/Google Chrome.app/Contents/Frameworks/Google Chrome Helper'])
def test_lock_pid_readably_not_the_browser_is_stale_and_clean(monkeypatch, tmp_path, executable):
    process = Process(12, '', ppid=999)  # would be refused if it were a browser
    monkeypatch.setattr(process, 'exe', lambda: executable)
    profile = hold(monkeypatch, tmp_path, process)
    monkeypatch.setattr(os, 'getpgid', lambda pid: pid)
    monkeypatch.setattr(process, 'cmdline', Mock(side_effect=AssertionError('read')))
    stop = Mock()
    monkeypatch.setattr(processes, 'stop_orphan_group', stop)
    browser_orphan.close_orphans(profile, frozenset())
    stop.assert_not_called()


@pytest.mark.parametrize('other', ['profile', 'type'])
def test_readable_chrome_on_another_profile_is_stale_and_clean(monkeypatch, tmp_path, other):
    process = Process(12, '')
    profile = hold(monkeypatch, tmp_path, process)
    base = process.cmdline()
    argv = [base[0], '--user-data-dir=/the/persons/own/profile'] if other == 'profile' else [*base, '--type=renderer']
    monkeypatch.setattr(process, 'cmdline', lambda: argv)
    monkeypatch.setattr(os, 'getpgid', lambda pid: pid)
    stop = Mock()
    monkeypatch.setattr(processes, 'stop_orphan_group', stop)
    browser_orphan.close_orphans(profile, frozenset())
    stop.assert_not_called()
    assert browser_orphan._chrome_is_ours(12, process.birth, profile) is None


def test_lock_with_another_hostname_still_stops_a_verified_headless_chrome(monkeypatch, tmp_path):
    process = Process(12, '')
    profile = hold(monkeypatch, tmp_path, process, host='a-hostname-from-another-network')
    monkeypatch.setattr(os, 'getpgid', lambda pid: pid)
    stopped = []
    monkeypatch.setattr(processes, 'stop_orphan_group',
                        lambda pid, check, *, on_signal, **_: (stopped.append((pid, check())), 'stopped')[1])
    browser_orphan.close_orphans(profile, frozenset())
    assert stopped == [(12, True)]


@pytest.mark.parametrize('failing', [None, 'ppid', 'uid', 'pgid', 'owned'])
def test_arguments_are_read_at_most_once_and_only_after_identity_checks(monkeypatch, tmp_path, failing):
    process = Process(12, '', ppid=999 if failing == 'ppid' else 1)
    if failing == 'uid':
        monkeypatch.setattr(process, 'uids', lambda: SimpleNamespace(real=os.getuid() + 1))
    profile = hold(monkeypatch, tmp_path, process)
    monkeypatch.setattr(os, 'getpgid', lambda pid: 200 if failing == 'pgid' else pid)
    calls = []
    plain = process.cmdline

    def spy():
        calls.append('cmdline')
        return plain()
    monkeypatch.setattr(process, 'cmdline', spy)
    for method in ('ppid', 'uids', 'exe', 'create_time', 'is_running'):
        real = getattr(process, method)
        # The start-time read reaches create_time with its ``monotonic`` keyword; the spy keeps that shape.
        monkeypatch.setattr(process, method,
                            lambda real=real, method=method, *args, **kwargs: (calls.append(method), real(*args, **kwargs))[1])
    monkeypatch.setattr(processes, 'stop_orphan_group', lambda pid, check, **_: 'stopped')
    owned = frozenset({12}) if failing == 'owned' else frozenset()
    if failing:
        with pytest.raises(browser_orphan.BrowserProfileInUse):
            browser_orphan.close_orphans(profile, owned)
        assert 'cmdline' not in calls
    else:
        browser_orphan.close_orphans(profile, owned)
        assert calls.count('cmdline') == 1
        assert calls.index('cmdline') > max(calls.index(m) for m in ('ppid', 'uids', 'exe'))


@pytest.mark.parametrize('target', ['garbage', 'host-', 'host-12x', '-12'])
def test_uninterpretable_lock_is_not_checked(tmp_path, target):
    (tmp_path / 'SingletonLock').symlink_to(target)
    with pytest.raises(browser_orphan.BrowserProfileInUse, match="couldn't check"):
        browser_orphan.close_orphans(str(tmp_path), frozenset())


def test_unreadable_lock_is_not_checked(tmp_path):
    (tmp_path / 'SingletonLock').write_text('not a symlink')
    with pytest.raises(browser_orphan.BrowserProfileInUse, match="couldn't check"):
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
