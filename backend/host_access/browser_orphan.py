"""Recover a saved profile from a headless Chrome orphaned by a previous backend."""
from __future__ import annotations

import json
import logging
import os
import socket
import stat
import time
from functools import partial
from pathlib import Path
from typing import Callable

import psutil

from host_access import browser_chrome, browser_identity as identity, browser_session_launch

logger = logging.getLogger(__name__)
HEADED_HOLDER = "A CORSIA browser window left from before a restart is still open. Please close that window, then try again."
UNVERIFIED_HOLDER = "CORSIA cannot verify or stop browser process {pid}. Please quit that process, then try again; agents cannot quit it."
UNCHECKED_PROFILE = "CORSIA could not check whether a browser still holds its saved profile. Please quit any browser using it, then try again."
_SAFE_STARTUP_MESSAGES = frozenset({
    browser_chrome.CHROME_EXITED, browser_chrome.CHROME_NOT_STARTED,
    browser_chrome.LISTENER_UNVERIFIED, browser_chrome.ENDPOINT_MISMATCH,
    browser_session_launch.STREAM_MISMATCH,
})


class BrowserProfileInUse(RuntimeError):
    """A live or unverified browser still holds the saved profile."""

    def __init__(self, pid: int | None, *, headed: bool = False) -> None:
        super().__init__(HEADED_HOLDER if headed else UNVERIFIED_HOLDER.format(pid=pid) if pid else UNCHECKED_PROFILE)


def startup_message(exc: BaseException) -> str:
    """Only known internal diagnostics are safe to put in the service log."""
    message = str(exc)
    return message if isinstance(exc, BrowserProfileInUse) or message in _SAFE_STARTUP_MESSAGES else "details withheld"


def _is_chrome_main(process: psutil.Process) -> bool:
    """The browser's main process by name; helpers (`Google Chrome Helper`) never hold a profile lock."""
    name = process.name().lower()
    return "chrome" in name and "helper" not in name


def _headless_verdict(process: psutil.Process, profile: str) -> bool | None:
    """Whether this one verified Chrome is headless on this profile: True, False (visible), None (not known).

    The only read of another process's arguments, made for one pid already verified by reads the
    agent shell allows. The agent-shell sandbox refuses it, and a refusal is None, never a guess.
    The arguments can carry tokens: they are compared here and never logged, returned or raised.
    """
    try:
        argv = process.cmdline()
    except (psutil.Error, OSError):
        return None
    if (not argv or f"--user-data-dir={profile}" not in argv
            or any(arg.startswith("--type=") for arg in argv)):
        return None
    return "--headless=new" in argv


def _chrome_is_ours(pid: int, birth: float, profile: str) -> bool | None:
    """The one answer to whether an orphaned Chrome group, found or recorded, is ours to stop.

    True: our orphaned headless Chrome on this profile. False: a visible window, left for the
    person. None: anything not proven, a group leader that is gone included.
    """
    try:
        process = identity.process_for_identity(pid)
        if not (process.is_running() and identity.process_create_time(process) == birth
                and process.ppid() == 1 and process.uids().real == os.getuid() and os.getpgid(pid) == pid
                and _is_chrome_main(process)):
            return None
        verdict = _headless_verdict(process, profile)
        if verdict is False:
            logger.info("left orphaned browser window pid=%s for the person", pid)
        return verdict
    except (psutil.Error, OSError, identity.BrowserIdentityError, identity.BrowserPidAbsent):
        return None


def _lock_holder(profile: str) -> int | None:
    """The pid Chrome's SingletonLock names, or None when nothing live can hold the profile.

    Chrome makes the lock a symlink to `<hostname>-<pid>` in the profile directory, so it is a file
    read, not a process read. No lock, or a lock from another host, is clean; a lock this read cannot
    interpret is not checked.
    """
    try:
        target = os.readlink(os.path.join(profile, "SingletonLock"))
    except FileNotFoundError:
        return None
    except OSError:
        raise BrowserProfileInUse(None) from None
    host, _, raw = target.rpartition("-")
    if not host or not raw.isascii() or not raw.isdigit():
        raise BrowserProfileInUse(None)
    return int(raw) if host == socket.gethostname() else None


def close_orphans(profile: str, owned_pids: frozenset[int]) -> None:
    """Close only a verified headless Chrome group leader on this exact profile, off-loop.

    The candidate is the pid in the profile's SingletonLock; no process's arguments are scanned.
    Any read this needs and is refused ends in BrowserProfileInUse (not checked), never clean.
    """
    from host_access.processes import stop_orphan_group

    pid = _lock_holder(profile)
    if pid is None or pid <= 1:
        return
    try:
        process = identity.process_for_identity(pid)
        birth = identity.process_create_time(process)
        if not process.is_running():
            return  # a stale lock: its pid is gone
        if (not _is_chrome_main(process) or pid in owned_pids or process.ppid() != 1 or process.uids().real != os.getuid()
                or os.getpgid(pid) != pid):
            raise BrowserProfileInUse(pid)
        verdict = _headless_verdict(process, profile)
    except (psutil.NoSuchProcess, psutil.ZombieProcess, ProcessLookupError, identity.BrowserPidAbsent):
        return
    except (psutil.Error, OSError, identity.BrowserIdentityError):
        raise BrowserProfileInUse(pid) from None
    if verdict is None:
        raise BrowserProfileInUse(pid)
    if verdict is False:
        raise BrowserProfileInUse(pid, headed=True)
    result = stop_orphan_group(
        pid, partial(_chrome_is_ours, pid, birth, profile),
        on_signal=lambda: logger.info("signalled orphaned Chrome pid=%s profile=%s", pid, Path(profile).name),
        ignore_zombie_leader=True,
    )
    if result == "unverified":
        raise BrowserProfileInUse(pid)


def _daemon_is_ours(pid: int, birth: float, directory: Path, session: str) -> bool | None:
    try:
        process = identity.process_for_identity(pid)
        if (not process.is_running() or identity.process_create_time(process) != birth
                or process.uids().real != os.getuid() or os.getpgid(pid) != pid):
            return None
        executable = process.exe()
        if not executable or "agent-browser" not in os.path.basename(executable):
            return None
        return True if identity.daemon_environment_matches(process, session=session, socket_dir=directory) else None
    except (psutil.Error, OSError, identity.BrowserIdentityError, identity.BrowserPidAbsent):
        return None


def _stop_record(pid: int, check: Callable[[], bool | None]) -> None:
    from host_access.processes import stop_orphan_group

    result = stop_orphan_group(pid, check, ignore_zombie_leader=True)
    if result == "unverified":
        logger.warning("browser orphan could not be verified pid=%s", pid)


def _stop_daemon(path: Path, directory: Path) -> None:
    session = path.stem
    if identity.SESSION_RE.fullmatch(session) is None:
        return
    pid = None
    try:
        raw, _ = identity.read_regular_sidecar(path, 64)
        pid = identity.parse_pid_sidecar(raw)
        process = identity.process_for_identity(pid)
        birth = identity.process_create_time(process)
        _stop_record(pid, partial(_daemon_is_ours, pid, birth, directory, session))
    except identity.BrowserPidAbsent:
        return
    except (psutil.Error, OSError, identity.BrowserIdentityError):
        if pid is not None:
            logger.warning("browser orphan could not be verified pid=%s", pid)


def _stop_chrome(path: Path, directory: Path) -> None:
    session = path.stem
    if identity.SESSION_RE.fullmatch(session) is None:
        return
    pid = None
    try:
        raw, _ = identity.read_regular_sidecar(path, 4096)
        record = json.loads(raw)
        pid, birth, profile = record["pid"], record["birth"], record["profile"]
        if (not isinstance(pid, int) or isinstance(pid, bool) or pid <= 1
                or not isinstance(birth, (int, float)) or not isinstance(profile, str) or not profile):
            return
        _stop_record(pid, partial(_chrome_is_ours, pid, birth, profile))
    except (ValueError, KeyError, TypeError, psutil.Error, OSError, identity.BrowserIdentityError):
        if isinstance(pid, int):
            logger.warning("browser orphan could not be verified pid=%s", pid)


def close_dead_sessions(own_directory: Path, *, root: Path | None = None) -> None:
    """Close lock-backed sessions of dead owners, without touching profile files."""
    from host_access import browser_owner_lock
    from host_access.browser_ports import SOCKET_ROOT

    deadline = time.monotonic() + 10.0
    try:
        own_directory = own_directory.resolve()
        directories = tuple((root or SOCKET_ROOT).resolve(strict=True).iterdir())
    except FileNotFoundError:
        return
    except OSError as error:
        logger.warning("browser orphan sweep could not read the socket root: %s", type(error).__name__)
        return
    for index, directory in enumerate(directories):
        if time.monotonic() >= deadline:
            logger.warning("browser orphan sweep hit its time limit; %d directories not checked",
                           len(directories) - index)
            return
        if directory == own_directory:
            continue
        try:
            metadata = directory.lstat()
            if (not stat.S_ISDIR(metadata.st_mode) or metadata.st_uid != os.getuid()
                    or stat.S_IMODE(metadata.st_mode) != 0o700):
                continue
            fd = browser_owner_lock.acquire(directory, create=False)
            if fd is None:
                continue
            try:
                for path in directory.glob("*.pid"):
                    if time.monotonic() >= deadline:
                        break
                    _stop_daemon(path, directory)
                for path in directory.glob(f"*{browser_owner_lock.CHROME_SUFFIX}"):
                    if time.monotonic() >= deadline:
                        break
                    _stop_chrome(path, directory)
            finally:
                browser_owner_lock.release(fd)
        except (OSError, identity.BrowserIdentityError) as error:
            logger.warning("browser orphan sweep skipped %s: %s", directory.name, type(error).__name__)
            continue
