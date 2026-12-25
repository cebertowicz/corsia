"""What CORSIA started is still recognized after the system clock moves, and a reused PID is still refused.

The clock is moved inside psutil with the shared ``move_clock`` fixture, so the system clock is
never touched. A record read after a move of 1 second or more must still name the process CORSIA
started; a pid that now belongs to another process is never signalled.
"""

from __future__ import annotations

import hashlib
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import psutil
import pytest

from automation import managed_process_recovery
from host_access import browser_identity as identity, browser_orphan, browser_owner_lock, browser_session_reap, group_probe, processes


# A CORSIA that loaded psutil after the change sees no change, so (2, 0) is a record read after a restart.
MOVES = [(0, 2), (0, -2), (2, 0), (-2, 0)]
SESSION = "sessionclock"

# On macOS the wall-clock value an older build saved is the start time itself while the clock is steady.
# Linux counts start times from boot, so there the saved value stops matching once the clock moves.
macos_old_record = pytest.mark.skipif(
    sys.platform != "darwin", reason="on Linux an older build's record can't outlive a clock change")


def _start_time(pid: int) -> float:
    """The start time a clock change doesn't move, read the way psutil itself reads it, so the
    tests below run against either build's source."""
    return psutil.Process(pid)._proc.create_time(monotonic=True)


def _running(pid: int) -> bool:
    try:
        return psutil.Process(pid).status() not in (psutil.STATUS_ZOMBIE, psutil.STATUS_DEAD)
    except psutil.NoSuchProcess:
        return False


def _wait_gone(pid: int, timeout: float = 10.0) -> None:
    deadline = time.monotonic() + timeout
    while psutil.pid_exists(pid):
        if time.monotonic() >= deadline:
            pytest.fail(f"process {pid} is still running")
        time.sleep(0.05)


_DETACH_WRAPPER = (
    "import os, sys\n"
    "pid = os.fork()\n"
    "if pid == 0:\n"
    "    os.setsid()\n"
    "    os.execv(sys.argv[1], sys.argv[1:])\n"
    "print(pid, flush=True)\n"
    "os._exit(0)\n"
)


def _spawn_detached(argv, *, ready):
    """Fork a child through a launcher that exits, and wait until the child really is the target
    process. The launcher prints the pid at fork, before setsid and execv run, so a stop or an
    identity read made before that would meet a group that is not there yet."""
    launcher = subprocess.Popen([sys.executable, "-c", _DETACH_WRAPPER, *argv],
                                stdout=subprocess.PIPE, text=True)
    pid = int(launcher.stdout.readline())
    launcher.wait(timeout=10)
    proc = psutil.Process(pid)
    deadline = time.monotonic() + 10.0
    while True:
        try:
            if os.getpgid(pid) == pid and ready(proc):
                return proc
        except (psutil.NoSuchProcess, psutil.ZombieProcess, ProcessLookupError):
            pass
        if time.monotonic() >= deadline:
            pytest.fail("the detached process never became its own group's target")
        time.sleep(0.05)


def _spawn_group_leader(argv):
    """A real process that leads its own group and is adopted by launchd, like a background command
    whose owner is gone: a stop of it settles, because nothing here leaves a zombie holding the group."""
    return _spawn_detached(argv, ready=lambda proc: (proc.cmdline() or [None])[0] == argv[0])


@pytest.fixture
def sleeper():
    proc = _spawn_group_leader(["/bin/sleep", "60"])
    yield proc
    if psutil.pid_exists(proc.pid):
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass


# --- stopping a background command -------------------------------------------------------------


@pytest.mark.parametrize(("written", "read"), MOVES)
def test_a_running_command_is_still_the_recorded_one(sleeper, move_clock, written, read):
    move_clock(written)
    record = SimpleNamespace(pid=sleeper.pid, pgid=sleeper.pid,
                             creation_fingerprint=processes._process_creation_fingerprint(sleeper.pid))
    move_clock(read)

    processes.ProcessOwner._assert_group_binding(None, record)  # no raise: it is still ours
    assert _running(sleeper.pid)


@pytest.mark.parametrize(("written", "read"), MOVES)
def test_a_group_left_by_a_restart_is_stopped(sleeper, move_clock, written, read):
    move_clock(written)
    row = {"pgid": sleeper.pid, "creation_fingerprint": processes._process_creation_fingerprint(sleeper.pid)}
    move_clock(read)

    assert managed_process_recovery._reconcile_orphan_group(row) == "stopped"
    _wait_gone(sleeper.pid)


# --- the shared browser's helper ---------------------------------------------------------------


@pytest.mark.parametrize(("written", "read"), MOVES)
def test_a_running_helper_is_not_reported_gone(move_clock, written, read):
    # Not a group leader, so a wrong answer here can never signal the test's own group.
    proc = subprocess.Popen(["/bin/sleep", "60"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL)
    try:
        move_clock(written)
        binding = SimpleNamespace(pid=proc.pid, birth=identity.creation_fingerprint(proc.pid), executable="")
        move_clock(read)

        assert browser_session_reap._daemon_gone(binding, None, SESSION) is False
        assert _running(proc.pid)
    finally:
        proc.kill()
        proc.wait()


# --- a saved Chrome record ----------------------------------------------------------------------


def _spawn_chrome_orphan(monkeypatch, tmp_path):
    """A real orphan that passes for this profile's headless Chrome: its own group, adopted by launchd.

    The stand-in is the test interpreter under a name containing "chrome"; only its executable path
    is faked, every identity read the code makes is the real one.
    """
    chrome = tmp_path / "chrome"
    chrome.symlink_to(sys.executable)
    profile = tmp_path / "profile"
    profile.mkdir()
    proc = _spawn_detached(
        [str(chrome), "-c", "import time; time.sleep(120)", "--headless=new",
         "--user-data-dir=" + str(profile)],
        ready=lambda p: "--headless=new" in (p.cmdline() or []))
    deadline = time.monotonic() + 10.0
    while proc.ppid() != 1:
        if time.monotonic() >= deadline:
            pytest.fail("launchd did not adopt the orphan")
        time.sleep(0.05)
    real_exe = psutil.Process.exe
    target = proc.pid
    monkeypatch.setattr(psutil.Process, "exe",
                        lambda self: "/usr/bin/chrome" if self.pid == target else real_exe(self))
    return proc, profile


def _chrome_record(tmp_path, pid, birth):
    directory = tmp_path / "sockets"
    directory.mkdir(mode=0o700)
    browser_owner_lock.record_chrome(directory, SESSION, pid, birth, str(tmp_path / "profile"))
    return directory / f"{SESSION}.chrome"


@pytest.mark.parametrize(("written", "read"), MOVES)
def test_a_saved_chrome_record_is_still_recognized(monkeypatch, tmp_path, move_clock, written, read):
    """The record the current build writes holds the start time, which no clock change moves."""
    proc, profile = _spawn_chrome_orphan(monkeypatch, tmp_path)
    try:
        move_clock(written)
        directory = tmp_path / "sockets"
        directory.mkdir(mode=0o700)
        browser_owner_lock.record_launched_chrome(
            directory, SESSION, SimpleNamespace(process=SimpleNamespace(pid=proc.pid)), str(profile))
        path = directory / f"{SESSION}.chrome"
        move_clock(read)

        browser_orphan._stop_chrome(path, tmp_path / "sockets")
        _wait_gone(proc.pid)
    finally:
        if psutil.pid_exists(proc.pid):
            os.killpg(proc.pid, signal.SIGKILL)


@macos_old_record
@pytest.mark.parametrize("seconds", [2, -2])
def test_a_chrome_record_an_older_build_saved_survives_a_clock_change(monkeypatch, tmp_path, move_clock, seconds):
    """The record an older build wrote holds the wall-clock create time; it is still recognized."""
    proc, _ = _spawn_chrome_orphan(monkeypatch, tmp_path)
    try:
        move_clock(0)
        birth = psutil.Process(proc.pid).create_time()
        path = _chrome_record(tmp_path, proc.pid, birth)
        move_clock(seconds)

        browser_orphan._stop_chrome(path, tmp_path / "sockets")
        _wait_gone(proc.pid)
    finally:
        if psutil.pid_exists(proc.pid):
            os.killpg(proc.pid, signal.SIGKILL)


@pytest.mark.parametrize("seconds", [2, -2])
def test_an_older_scale_record_is_matched_on_the_old_scale(monkeypatch, tmp_path, move_clock, seconds):
    """With the clock stable but off since psutil loaded, the saved wall-clock value differs from the
    start time, as the two scales do on Linux; the record is still recognized on that scale."""
    proc, _ = _spawn_chrome_orphan(monkeypatch, tmp_path)
    try:
        move_clock(seconds)
        birth = psutil.Process(proc.pid).create_time()
        assert birth != _start_time(proc.pid)  # the two values differ, as on Linux
        path = _chrome_record(tmp_path, proc.pid, birth)

        browser_orphan._stop_chrome(path, tmp_path / "sockets")
        _wait_gone(proc.pid)
    finally:
        if psutil.pid_exists(proc.pid):
            os.killpg(proc.pid, signal.SIGKILL)


# --- a group member recorded before the change ---------------------------------------------------


@pytest.mark.parametrize(("written", "read"), MOVES)
def test_a_recorded_group_member_is_still_the_same_member(sleeper, move_clock, written, read):
    move_clock(written)
    births = group_probe.group_member_births(sleeper.pid)
    if sleeper.pid not in births:
        pytest.skip("this sandbox refuses the process list the backend reads")
    move_clock(read)

    assert group_probe.holds_recorded_member(sleeper.pid, births) is True


# --- records an older build saved: the background command ----------------------------------------


def _legacy_fingerprint(pid: int) -> str:
    return hashlib.sha256(f"{pid}\0{psutil.Process(pid).create_time():.6f}".encode()).hexdigest()


@macos_old_record
def test_a_record_an_older_build_saved_survives_a_clock_change(sleeper, move_clock):
    move_clock(0)
    legacy = _legacy_fingerprint(sleeper.pid)
    move_clock(2)

    row = {"pgid": sleeper.pid, "creation_fingerprint": legacy}
    assert managed_process_recovery._reconcile_orphan_group(row) == "stopped"
    _wait_gone(sleeper.pid)


@pytest.mark.parametrize("seconds", [2, -2])
def test_an_older_scale_record_of_a_background_command_is_matched_on_the_old_scale(sleeper, move_clock, seconds):
    """Recorded and read with the clock stable but off: the saved wall-clock fingerprint differs
    from the start-time one, and the record is still recognized on that scale."""
    move_clock(seconds)
    legacy = _legacy_fingerprint(sleeper.pid)
    assert legacy != processes._process_creation_fingerprint(sleeper.pid)  # the two values differ

    row = {"pgid": sleeper.pid, "creation_fingerprint": legacy}
    assert managed_process_recovery._reconcile_orphan_group(row) == "stopped"
    _wait_gone(sleeper.pid)


# --- a reused process ID is refused, and nothing is signalled ------------------------------------


def _fingerprint_of_start(pid: int, started: float) -> str:
    """The fingerprint form the fingerprint functions hash, for a start time that is not the pid's."""
    return hashlib.sha256(f"{pid}\0{started:.6f}".encode()).hexdigest()


def test_a_reused_command_id_is_refused_when_stopping(sleeper):
    record = SimpleNamespace(
        pid=sleeper.pid, pgid=sleeper.pid,
        creation_fingerprint=_fingerprint_of_start(sleeper.pid, _start_time(sleeper.pid) + 1.0))
    with pytest.raises(processes.ProcessCleanupError, match="identity changed"):
        processes.ProcessOwner._assert_group_binding(None, record)
    assert _running(sleeper.pid)


def test_a_reused_command_id_is_refused_after_a_restart(sleeper):
    row = {"pgid": sleeper.pid,
           "creation_fingerprint": _fingerprint_of_start(sleeper.pid, _start_time(sleeper.pid) + 1.0)}
    assert managed_process_recovery._reconcile_orphan_group(row) == "already_gone"
    assert _running(sleeper.pid)  # the occupant of the recorded id was never signalled


def test_a_reused_helper_id_is_not_stopped_as_the_recorded_daemon():
    proc = subprocess.Popen(["/bin/sleep", "60"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL)
    try:
        binding = SimpleNamespace(
            pid=proc.pid,
            birth=identity.creation_fingerprint_material(
                proc.pid, psutil.Process(proc.pid)._proc.create_time(monotonic=True) + 1.0),
            executable="")
        assert browser_session_reap._daemon_gone(binding, None, SESSION) is True  # recorded daemon is gone
        assert _running(proc.pid)  # and the process now holding the id was not signalled
    finally:
        proc.kill()
        proc.wait()


def test_a_reused_chrome_id_is_never_signalled(monkeypatch, tmp_path, caplog):
    proc, _ = _spawn_chrome_orphan(monkeypatch, tmp_path)
    try:
        path = _chrome_record(tmp_path, proc.pid, _start_time(proc.pid) - 1.0)
        browser_orphan._stop_chrome(path, tmp_path / "sockets")
        assert _running(proc.pid)
        assert f"browser orphan could not be verified pid={proc.pid}" in caplog.text
    finally:
        os.killpg(proc.pid, signal.SIGKILL)
        proc.wait()


def test_a_group_member_with_another_start_time_is_not_held(sleeper):
    births = group_probe.group_member_births(sleeper.pid)
    if sleeper.pid not in births:
        pytest.skip("this sandbox refuses the process list the backend reads")
    births[sleeper.pid] += 1.0  # another start time: the pid belongs to another process now
    assert group_probe.holds_recorded_member(sleeper.pid, births) is False


# --- the lock's staleness check still judges by wall-clock time ----------------------------------


def _profile_with_lock(profile: Path, pid: int, mtime: float) -> str:
    lock = profile / "SingletonLock"
    lock.symlink_to(f"host-{pid}")
    os.utime(lock, ns=(int(mtime * 1e9), int(mtime * 1e9)), follow_symlinks=False)
    return str(profile)


@pytest.mark.parametrize("lock_before_start", [True, False])
def test_the_lock_staleness_check_keeps_judging_by_wall_clock(monkeypatch, tmp_path, move_clock, lock_before_start):
    """The lock's mtime is a wall-clock time, so the comparison keeps the wall-clock read.

    The clock is moved 5 seconds after psutil loaded, so the wall-clock create time moves by more
    than the 2-second tolerance; only that value makes a lock written in between stale.
    """
    proc, profile = _spawn_chrome_orphan(monkeypatch, tmp_path)
    try:
        before = psutil.Process(proc.pid).create_time()
        move_clock(5)
        created = psutil.Process(proc.pid).create_time()
        assert created - before == pytest.approx(5.0, abs=0.01)
        profile_path = _profile_with_lock(
            profile, proc.pid, before + 1.0 if lock_before_start else created - 1.0)

        if lock_before_start:
            # The lock predates the process by more than the tolerance: stale, so the pid holding
            # it is left alone.
            assert browser_orphan.close_orphans(profile_path, frozenset()) is None
            assert _running(proc.pid)
        else:
            # The lock postdates the process's start: not stale, so the holder is this profile's
            # headless browser and is stopped.
            assert browser_orphan.close_orphans(profile_path, frozenset()) is None
            _wait_gone(proc.pid)
    finally:
        if psutil.pid_exists(proc.pid):
            os.killpg(proc.pid, signal.SIGKILL)
            proc.wait()