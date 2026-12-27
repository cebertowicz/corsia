"""Remove temporary browser profiles no live browser owns, at backend startup.

A launch holds a shared lock on the profile root from creating its copy until its owner record is written,
so the sweep's exclusive lock sees every copy either recorded or finished.
"""
from __future__ import annotations

import asyncio
import fcntl
import json
import logging
import os
import shutil
import stat
from pathlib import Path

from host_access import browser_identity, browser_launch

log = logging.getLogger(__name__)


def lock_folder(folder: Path, *, exclusive: bool, nonblocking: bool = False) -> int:
    """Lock a private folder: shared by whoever writes in it, exclusive for the sweep that clears it."""
    fd = os.open(folder, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0))
    try:
        info = os.fstat(fd)
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
            raise ValueError("invalid folder lock")
        fcntl.flock(fd, (fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH) | (fcntl.LOCK_NB if nonblocking else 0))
        return fd
    except BaseException:
        os.close(fd)
        raise


async def share_folder(folder: Path) -> int:
    """Take the shared lock without stopping the event loop while a sweep holds the folder."""
    locking = asyncio.create_task(asyncio.to_thread(lock_folder, folder, exclusive=False))
    try:
        return await asyncio.shield(locking)
    except asyncio.CancelledError:
        os.close(await locking)
        raise


def clear_abandoned(folder: Path, pattern: str, kind: str) -> int:
    """Remove the folders a killed backend left in ``folder``, at backend startup; return the count.

    Whoever makes one shares a lock on ``folder`` for as long as it is in use, so the exclusive lock is free only
    once nobody does.
    """
    try:
        if not stat.S_ISDIR(folder.lstat().st_mode) or not shutil.rmtree.avoids_symlink_attacks:
            return 0
        lock = lock_folder(folder, exclusive=True, nonblocking=True)
    except FileNotFoundError:
        return 0  # None was ever made on this install.
    except BlockingIOError:
        log.info("abandoned %s sweep skipped: one is still in use", kind)
        return 0
    except (OSError, ValueError):
        log.warning("abandoned %s sweep could not lock the browser folder", kind)
        return 0
    removed = 0
    try:
        for left in folder.glob(pattern):
            if left.is_symlink():
                continue
            try:
                shutil.rmtree(left)
                removed += 1
            except OSError as exc:
                log.warning("abandoned %s not removed: %s", kind, type(exc).__name__)
    finally:
        os.close(lock)
    if removed:
        log.info("abandoned %s folders removed: %d", kind, removed)
    return removed


def _live_profiles(socket_root: Path) -> set[str]:
    try:
        directories = list(socket_root.iterdir())
    except FileNotFoundError:
        return set()
    live: set[str] = set()
    for directory in directories:
        if not stat.S_ISDIR(directory.lstat().st_mode):
            continue
        for sidecar in directory.glob("*.chrome"):
            raw, _ = browser_identity.read_regular_sidecar(sidecar, 4096)
            data = json.loads(raw)
            pid, profile = data["pid"], data["profile"]
            if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 1 or not isinstance(profile, str):
                raise ValueError("invalid browser owner record")
            try:
                os.killpg(pid, 0)
            except ProcessLookupError:
                continue
            except PermissionError:
                pass  # An uninspectable group is treated as live.
            live.add(profile)
    return live


def sweep(*, profile_root: Path | None = None, socket_root: Path | None = None) -> int:
    """Remove ``session-*`` directories absent from every live browser owner record; return the count."""
    from host_access.browser_ports import SOCKET_ROOT
    root = profile_root or browser_launch.profile_root()
    try:
        if not stat.S_ISDIR(root.lstat().st_mode) or not shutil.rmtree.avoids_symlink_attacks:
            return 0
        fd = lock_folder(root, exclusive=True, nonblocking=True)
    except BlockingIOError:
        log.info("temporary browser profile sweep skipped: a launch holds the profile root")
        return 0
    except (OSError, ValueError):
        log.warning("temporary browser profile sweep could not verify ownership")
        return 0
    try:
        try:
            live = _live_profiles(socket_root or SOCKET_ROOT)
            candidates = list(root.glob("session-*"))
        except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError, browser_identity.BrowserIdentityError):
            log.warning("temporary browser profile sweep could not verify ownership")
            return 0
        removed = 0
        failures: dict[str, int] = {}
        for folder in candidates:
            try:
                info = folder.lstat()
                if not stat.S_ISDIR(info.st_mode) or str(folder) in live:
                    continue
                shutil.rmtree(folder)
                removed += 1
            except OSError as exc:
                failures[type(exc).__name__] = failures.get(type(exc).__name__, 0) + 1
        for kind, count in sorted(failures.items()):
            log.warning("temporary browser profiles not removed: %d (%s)", count, kind)
        log.info("temporary browser profiles removed: %d", removed)
        return removed
    finally:
        os.close(fd)
