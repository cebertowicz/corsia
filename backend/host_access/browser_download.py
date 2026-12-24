"""Download Chrome with the pinned installer directly into protected private state."""
from __future__ import annotations

import fcntl
import json
import logging
import os
import shutil
import stat
import tempfile
import time
from pathlib import Path

from host_access import browser_cli, browser_executables, browser_identity as identity, browser_launch
from host_access.browser_copy_sweep import lock_profile_root

logger = logging.getLogger(__name__)
_ATTEMPT_PREFIX = "chrome-home-"
NEEDS_CHROME = "Shared browser needs Google Chrome installed (or a verified Chrome for Testing)"


def _discard_cached(root: Path) -> None:
    # The fixed completed-install directory is distinct from in-flight attempts.
    # Marker contents never select a deletion target.
    marker = root / "chrome-download.json"
    marker.unlink(missing_ok=True)
    for home in (root / "chrome-installed",):
        if home.is_symlink():
            home.unlink()
        elif home.is_dir():
            shutil.rmtree(home)


def cached_chrome() -> str | None:
    root = browser_executables.runtime_root()
    marker = root / "chrome-download.json"
    if not marker.exists():
        _discard_cached(root)
        return None
    try:
        metadata = json.loads(marker.read_text())
        if metadata["agent_browser_version"] != browser_executables.PINNED_NATIVE_VERSION:
            raise ValueError("installer pin changed")
        relative = Path(metadata["executable"])
        if relative.is_absolute() or relative.parts[0] != "chrome-installed" or ".." in relative.parts:
            raise ValueError("invalid private installation path")
        executable = (root / relative).resolve(strict=True)
        if not executable.is_relative_to(root) or not executable.is_file():
            raise ValueError("invalid private executable")
        return str(executable)
    except (OSError, ValueError, KeyError, TypeError, IndexError):
        _discard_cached(root)
        return None


def _new_attempt(root: Path) -> tuple[Path, int]:
    """Make a folder for one download and lock it; the installer inherits the lock.

    The lock is held while this process or the installer is alive, whichever ends last, so
    ``sweep_abandoned`` can tell an abandoned folder from one still being written. The shared lock on
    ``root`` keeps the sweep from seeing the folder before it is locked.
    """
    guard = lock_profile_root(root, exclusive=False)
    try:
        home = Path(tempfile.mkdtemp(prefix=_ATTEMPT_PREFIX, dir=root))
        try:
            return home, lock_profile_root(home, exclusive=True, nonblocking=True)
        except BaseException:
            home.rmdir()  # Nothing has written to it yet.
            raise
    finally:
        os.close(guard)


def _failed_attempt(home: Path, lock: int, result: browser_cli.CommandResult | None) -> None:
    if result is not None and result.settlement is not None:
        def settled(task):
            if not task.cancelled() and task.exception() is None and task.result():
                shutil.rmtree(home, ignore_errors=True)
            os.close(lock)  # Only now: the spawn can finish after ``invoke`` returns, and must still inherit it.
        result.settlement.add_done_callback(settled)
        return
    if result is None or result.completion != "unknown":
        shutil.rmtree(home, ignore_errors=True)
    else:
        logger.warning("private Chrome installer exit unresolved; keeping its temporary home until a later start")
    os.close(lock)


def sweep_abandoned() -> int:
    """Remove downloads that a killed backend left behind, at backend startup; return the count.

    A folder whose lock is held is still being written, possibly by an installer that outlived its
    backend, and is kept.
    """
    root = browser_launch.profile_root() / "runtime"
    locked: list[tuple[Path, int]] = []
    try:
        if not stat.S_ISDIR(root.lstat().st_mode) or not shutil.rmtree.avoids_symlink_attacks:
            return 0
        guard = lock_profile_root(root, exclusive=True, nonblocking=True)
    except FileNotFoundError:
        return 0  # No agent has used the browser on this install.
    except BlockingIOError:
        logger.info("abandoned Chrome download sweep skipped: a download is starting")
        return 0
    except (OSError, ValueError):
        logger.warning("abandoned Chrome download sweep could not lock the browser folder")
        return 0
    try:
        for home in root.glob(_ATTEMPT_PREFIX + "*"):
            try:
                locked.append((home, lock_profile_root(home, exclusive=True, nonblocking=True)))
            except BlockingIOError:
                logger.info("Chrome download kept: its installer is still running")
            except (OSError, ValueError):
                logger.warning("Chrome download kept: its folder could not be locked")
    finally:
        os.close(guard)
    removed = 0
    for home, lock in locked:
        try:
            shutil.rmtree(home)
            removed += 1
        except OSError as exc:
            logger.warning("abandoned Chrome download not removed: %s", type(exc).__name__)
        finally:
            os.close(lock)
    if removed:
        logger.info("abandoned Chrome downloads removed: %d", removed)
    return removed


async def install(native: str, socket_dir: Path) -> str:
    """0.31.2 install.rs selects HOME and fetches Google's live Stable manifest.

    The installer pin, not a Chrome version constant, invalidates this private cache.
    A fresh directory prevents its existing-executable shortcut from trusting a partial install.
    """
    if cached := cached_chrome():
        return cached
    root = browser_executables.runtime_root()
    home, lock = _new_attempt(root)
    started = time.monotonic()
    result = None
    try:
        result = await browser_cli.invoke((native, "install"), socket_dir=socket_dir,
                                         config_path=socket_dir / "config.json", home=home,
                                         timeout=browser_cli.CHROME_INSTALL_TIMEOUT, pass_fds=(lock,))
        candidates = sorted((home / ".agent-browser" / "browsers").glob("chrome-*/**/Google Chrome for Testing"))
        if result.returncode or result.timed_out or result.completion != "exited" or not candidates:
            logger.warning("private Chrome install failed: completion=%s timed_out=%s exit=%s",
                           result.completion, result.timed_out, result.returncode)
            raise identity.BrowserIdentityError(NEEDS_CHROME)
        executable = candidates[-1].resolve(strict=True)
        if not executable.is_file() or not executable.is_relative_to(home):
            raise identity.BrowserIdentityError(NEEDS_CHROME)
        size = sum(path.stat().st_size for path in home.rglob("*") if path.is_file())
        relative = executable.relative_to(home)
        installed = root / "chrome-installed"
        home.replace(installed)
        home = installed
        executable = installed / relative
        marker = root / "chrome-download.json"
        marker.write_text(json.dumps({"executable": str(executable.relative_to(root)),
                                      "agent_browser_version": browser_executables.PINNED_NATIVE_VERSION}))
        marker.chmod(0o600)
        logger.info("private Chrome installation: bytes=%s elapsed_seconds=%.2f", size, time.monotonic() - started)
    except browser_cli.CommandCancelled as exc:
        _failed_attempt(home, lock, exc.result)
        raise
    except BaseException as exc:
        _failed_attempt(home, lock, result)
        if isinstance(exc, (OSError, ValueError, KeyError, TypeError)):
            raise identity.BrowserIdentityError(NEEDS_CHROME + "; try browser setup again") from exc
        raise
    os.close(lock)
    return str(executable)


def is_private_download(executable: str) -> bool:
    path = Path(executable).resolve(strict=True)
    if not path.is_relative_to(browser_executables.runtime_root()):
        return False
    cached = cached_chrome()
    return cached is not None and Path(cached) == path
