"""Recover a saved profile from a headless Chrome orphaned by a previous backend."""
from __future__ import annotations

import json
import logging
import os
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
UNCHECKED_PROFILE = ("CORSIA couldn't check whether a browser is still using the agents' saved browser profile. "
                     "Quit any browser using that profile, then try again.")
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
    """The browser's main process, by its executable's basename (libproc path, no argv read).

    process.name() is not used: psutil extends a long kernel name by reading the arguments, which
    would be a second read of them on a pid not yet verified. Helpers never hold a profile lock.
    """
    executable = os.path.basename(process.exe()).lower()
    return "chrome" in executable and "helper" not in executable


_HEADLESS, _VISIBLE, _OTHER, _REFUSED = "headless", "visible", "other", "refused"


def _headless_mode(process: psutil.Process, profile: str) -> str:
    """Whether this one verified Chrome main is headless on this profile.

    The only read of another process's arguments, made once for a pid already verified by reads the
    agent shell allows. _REFUSED: the read failed (not checked, never a guess). _OTHER: it was read
    and is not a main browser on this profile (a stale lock). Otherwise _HEADLESS or _VISIBLE.
    The arguments can carry tokens: they are compared here and never logged, returned or raised.
    """
    try:
        argv = process.cmdline()
    except (psutil.NoSuchProcess, psutil.ZombieProcess):
        return _OTHER
    except (psutil.Error, OSError, SystemError):  # a process that exits mid-read: not checked
        return _REFUSED
    if (not argv or f"--user-data-dir={profile}" not in argv
            or any(arg.startswith("--type=") for arg in argv)):
        return _OTHER
    return _HEADLESS if "--headless=new" in argv else _VISIBLE


def _birth_holds(process: psutil.Process, birth: float) -> bool:
    """Whether the recorded birth is this process's. A record an older build saved holds the
    wall-clock ``create_time()``; only a reused pid could match that by chance, and the rest of
    the proof still has to hold. The start time a clock change doesn't move is the primary form."""
    if identity.process_start_time(process) == birth:
        return True
    return identity.process_create_time(process) == birth


def _chrome_is_ours(pid: int, birth: float, profile: str) -> bool | None:
    """The one answer to whether an orphaned Chrome group, found or recorded, is ours to stop.

    True: our orphaned headless Chrome on this profile. False: a visible window, left for the
    person. None: anything not proven, a group leader that is gone included.
    """
    try:
        process = identity.process_for_identity(pid)
        if not (process.is_running() and _birth_holds(process, birth)
                and process.ppid() == 1 and process.uids().real == os.getuid() and os.getpgid(pid) == pid
                and _is_chrome_main(process)):
            return None
        mode = _headless_mode(process, profile)
        if mode == _VISIBLE:
            logger.info("left orphaned browser window pid=%s for the person", pid)
            return False
        return True if mode == _HEADLESS else None
    except (psutil.Error, OSError, SystemError, identity.BrowserIdentityError, identity.BrowserPidAbsent):
        return None


def _lock_holder(profile: str) -> int | None:
    """The pid Chrome's SingletonLock names, or None when there is no lock.

    Chrome makes the lock a symlink to `<hostname>-<pid>` in the profile directory, so it is a file
    read, not a process read. The hostname is ignored: it changes with the network while the
    profile and its browser stay local. A lock this read cannot interpret is not checked.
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
    return int(raw)


_LOCK_START_TOLERANCE = 2.0  # seconds; Chrome writes its lock a moment after it starts


def _started_after_lock(birth: float, profile: str) -> bool:
    """A process that began after the lock was written cannot be the browser that wrote it.

    Chrome's lock is written after its own start, so a holder created clearly later is a reused pid
    and the lock is stale. An unreadable lock time decides nothing: the identity reads still run.
    """
    try:
        written = os.lstat(os.path.join(profile, "SingletonLock")).st_mtime
    except OSError:
        return False
    return birth > written + _LOCK_START_TOLERANCE


def close_orphans(profile: str, owned_pids: frozenset[int]) -> None:
    """Close only a verified headless Chrome group leader on this exact profile, off-loop.

    The candidate is the pid in the profile's SingletonLock; no process's arguments are scanned.
    A lock whose pid is gone, or readably not this profile's main browser, is stale and clean. Any
    read this needs and is refused ends in BrowserProfileInUse (not checked), never clean.
    """
    from host_access.processes import stop_orphan_group

    pid = _lock_holder(profile)
    if pid is None or pid <= 1:
        return
    try:
        process = identity.process_for_identity(pid)
        # The lock's mtime is a wall-clock time, so the staleness check keeps the wall-clock read;
        # the stop check below compares the recorded birth on the start-time scale.
        created = identity.process_create_time(process)
        birth = identity.process_start_time(process)
        if not process.is_running() or _started_after_lock(created, profile) or not _is_chrome_main(process):
            return  # a stale lock: its pid is gone or now belongs to another program
        if (pid in owned_pids or process.ppid() != 1 or process.uids().real != os.getuid()
                or os.getpgid(pid) != pid):
            raise BrowserProfileInUse(pid)
        mode = _headless_mode(process, profile)
    except (psutil.NoSuchProcess, psutil.ZombieProcess, ProcessLookupError, identity.BrowserPidAbsent):
        return
    except (psutil.Error, OSError, SystemError, identity.BrowserIdentityError):
        raise BrowserProfileInUse(pid) from None
    if mode == _OTHER:
        return  # readable arguments of another profile, or a helper: not this profile's holder
    if mode == _REFUSED:
        raise BrowserProfileInUse(pid)
    if mode == _VISIBLE:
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
        if (not process.is_running() or identity.process_start_time(process) != birth
                or process.uids().real != os.getuid() or os.getpgid(pid) != pid):
            return None
        executable = process.exe()
        if not executable or "agent-browser" not in os.path.basename(executable):
            return None
        return True if identity.daemon_environment_matches(process, session=session, socket_dir=directory) else None
    except (psutil.Error, OSError, SystemError, identity.BrowserIdentityError, identity.BrowserPidAbsent):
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
        birth = identity.process_start_time(process)
        _stop_record(pid, partial(_daemon_is_ours, pid, birth, directory, session))
    except identity.BrowserPidAbsent:
        return
    except (psutil.Error, OSError, SystemError, identity.BrowserIdentityError):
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
        # The saved birth may be either value: an older build saved the wall-clock create time.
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
                # Files that owner's agents attached; its browsers are closed, so no page can still send them.
                from host_access import browser_upload
                browser_upload.drop_owner(directory)
            finally:
                browser_owner_lock.release(fd)
        except (OSError, identity.BrowserIdentityError) as error:
            logger.warning("browser orphan sweep skipped %s: %s", directory.name, type(error).__name__)
            continue
