"""Which saved sign-in a managed browser session launches with, and the copy a concurrent one starts from.

Chrome locks a profile to one running browser. The first session of an owner holds the shared profile; a
session that starts while it is held launches on a throwaway profile seeded with a copy of the holder's
sign-in (read over CDP, restored with agent-browser's ``state load``), kept in private state and removed on close.
Cookies a copy gains are written back to the profile's browser when the copy closes, or kept until it next runs.
A session whose owning user cannot be resolved receives neither the profile nor a copy.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import subprocess
import sys
import time
from dataclasses import replace
from pathlib import Path
from typing import Any, Mapping, Sequence

from host_access import (browser_cdp, browser_cli, browser_copy_state, browser_executables,
                         browser_identity as identity, browser_launch)

logger = logging.getLogger(__name__)
# Restoring the copied sign-in into the copy's browser before its first action; past this the copy's launch
# fails as "saved sign-in could not be restored" instead of hanging. 30 s is the limit the state step has
# had since sign-in copies began (#1546).
_STATE_LOAD_TIMEOUT = 30.0
# Reading the holder's sign-in for a copy, while the holder's own commands wait on its lock; past this the
# copy starts signed out and the holder is freed. browser_copy_state keeps its reads inside this.
_COPY_READ_TIMEOUT = 30.0
# The Network.Cookie fields Storage.setCookies accepts back as a CookieParam.
_COOKIE_PARAMS = ("name", "value", "domain", "path", "secure", "httpOnly", "sameSite", "expires",
                  "priority", "sourceScheme", "sourcePort", "partitionKey")
_SIGNIN_MISSED = "Saved sign-in wasn't used this time. This browser starts signed out."
STREAM_MISMATCH = "managed browser stream did not use its reserved listener"


class CopyRestoreError(RuntimeError):
    """The copied sign-in could not be restored before the first action."""


async def _acquire_owner_lock(owner: Any) -> None:
    from host_access.browser_owner_lock import acquire

    task = asyncio.create_task(asyncio.to_thread(acquire, owner.socket_dir, create=True))
    try:
        owner._lifetime_lock = await asyncio.shield(task)
    except asyncio.CancelledError:
        owner._lifetime_lock = await task
        raise
    if owner._lifetime_lock is None:
        raise identity.BrowserIdentityError("browser owner lock is unavailable")


async def pin_native(owner: Any, *, changed_message: str) -> None:
    """Resolve and pin both native executables before session admission."""
    from host_access.browser_session_state import BrowserSetupError
    async with owner._native_lock:
        try:
            path, fingerprint = await asyncio.to_thread(browser_cli.resolve_native, owner.binary)
            if owner._native is not None:
                if (path, fingerprint) != owner._native_source:
                    raise identity.BrowserIdentityChanged(changed_message)
                return
            source_identity = (path, fingerprint)
            if sys.platform == "darwin":
                path = await asyncio.to_thread(browser_executables.private_native, path)
            path, fingerprint = await asyncio.to_thread(browser_cli.resolve_native, path)
            owner.socket_dir = await asyncio.to_thread(identity.ensure_private_dir, owner.socket_dir)
            if owner._lifetime_lock is None:
                await _acquire_owner_lock(owner)
            from host_access.browser_environment import prepare_config
            await asyncio.to_thread(prepare_config, owner.socket_dir)
            result = await owner._invoke((path, "--version"), timeout=5.0)
            if result.completion != "exited" or result.timed_out or result.returncode:
                raise identity.BrowserIdentityError(
                    f"`agent-browser --version` did not succeed; {browser_cli.install_hint()}")
            version = browser_cli.admitted_version(result.stdout)
            if await asyncio.to_thread(browser_cli.resolve_native, owner.binary) != source_identity:
                raise identity.BrowserIdentityChanged(changed_message)
            chrome, source = await select_chrome(owner, path)
            user_agent = browser_launch.user_agent(await asyncio.to_thread(browser_launch.chrome_major, chrome))
            await asyncio.to_thread(prepare_directories)
            owner._native_source = source_identity
            owner._native = browser_cli.NativeExecutable(path, fingerprint, version)
            owner._chrome = chrome
            owner._user_agent = user_agent
            logger.info("managed Chrome resolved from %s (%s)", chrome, source)
        except identity.BrowserIdentityError as exc:
            # Setup refusal precedes admission; it never enters cleanup state.
            raise BrowserSetupError(str(exc)) from exc
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            raise BrowserSetupError("Shared browser setup could not complete; try browser setup again") from exc


async def start_chrome(owner: Any, runtime: Any) -> None:
    """Start the producer before agent-browser is permitted to attach."""
    from host_access.browser_chrome import ChromeProcess
    if sys.platform != "darwin":
        return  # Preserve native-owned Linux launch; saved profiles are refused at admission.
    assert owner._chrome is not None
    from host_access.browser_download import is_private_download
    if not await asyncio.to_thread(is_private_download, owner._chrome):
        await asyncio.to_thread(browser_executables.verify_google, owner._chrome)
    if runtime.record.profile:
        from host_access.browser_orphan import close_orphans
        owned = frozenset(item.chrome.process.pid for item in owner._sessions.values()
                          if item.chrome is not None and not item.chrome.closed)
        await asyncio.to_thread(close_orphans, runtime.record.profile, owned)
        # No browser runs on the profile now; this session starts without the last browser's pages.
        await asyncio.to_thread(browser_launch.forget_open_pages, runtime.record.profile)
    runtime.chrome = await ChromeProcess.launch(
        owner._chrome, profile=runtime.record.profile,
        headless=not runtime.record.show_window, ua=owner._user_agent,
        record=(owner.socket_dir, runtime.record.session))
    runtime.chrome.release_stream()
    if runtime.record.profile:
        from host_access.browser_grant_cleanup import recover_launch
        await recover_launch(runtime)
        await apply_kept_signins(runtime)
    runtime.attempt_started_at = time.time()
    runtime.attempt = browser_cli.CommandResult(-1, "", "", completion="unknown")
    try:
        runtime.attempt = await owner._invoke(owner._session_argv(runtime, ("stream", "status")), timeout=5)
    except browser_cli.CommandCancelled as exc:
        runtime.attempt = exc.result
        raise
    await owner._observe_attempt(runtime)
    await verify_stream(owner, runtime, runtime.attempt)


async def verify_stream(owner: Any, runtime: Any, result: Any = None) -> None:
    """The native daemon may fall back to another port; refuse that session."""
    from host_access.browser_chrome import require_listener
    import json
    assert runtime.chrome is not None and runtime.record.binding is not None
    if result is None:
        result = await owner._invoke(owner._session_argv(runtime, ("stream", "status")), timeout=5)
    try:
        data = json.loads(result.stdout)
        actual = data.get("data", {}).get("port")
    except (ValueError, AttributeError):
        actual = None
    if result.returncode or result.timed_out or result.completion != "exited" or actual != runtime.chrome.stream_port:
        raise RuntimeError(STREAM_MISMATCH)
    await asyncio.to_thread(require_listener, runtime.record.binding.pid, actual)


async def close_after_failure(runtime: Any, cause: BaseException | None = None) -> Exception | None:
    """Retain an unresolved Chrome handle; the log names ``cause``, which the returned error replaces upstream."""
    from host_access.browser_session_state import BrowserSessionCleanupError, error_name
    if runtime.chrome is None:
        return None
    try:
        await asyncio.shield(runtime.chrome.close())
        runtime.chrome = None
        return None
    except Exception:
        logger.exception("managed Chrome cleanup also failed during session recovery (after %s)",
                         error_name(cause) if cause is not None else "a reap")
        return BrowserSessionCleanupError("managed Chrome cleanup could not be verified")


async def resolve_profile(thread_id: str) -> tuple[str | None, str | None]:
    """Resolve the saved profile and any notice about platform availability."""
    profile = await asyncio.to_thread(browser_launch.profile_dir, thread_id)
    if profile is not None and sys.platform == "linux":
        return None, "Saved sign-in isn't available on Linux. This browser starts signed out and forgets sign-ins when it closes."
    return (str(profile), None) if profile is not None else (None, _SIGNIN_MISSED)


def assign(sessions: Mapping[str, Any], profile: str | None, thread_id: str) -> tuple[str | None, str | None]:
    """Transfer an idle reservation, or copy from a holder that has started launching."""
    if profile is None:
        return None, None
    holder = next((runtime for runtime in sessions.values() if runtime.record.profile == profile), None)
    if holder is None:
        return profile, None
    if holder.record.binding is None and not holder.command_lock.locked() and holder.attempt is None:
        previous = holder.record.thread_id
        holder.record = replace(holder.record, profile=None, copy_of=thread_id)
        for waiting in sessions.values():
            if (waiting is not holder and waiting.record.copy_of == previous and waiting.attempt is None
                    and not waiting.command_lock.locked()):
                waiting.record = replace(waiting.record, copy_of=thread_id)
        return profile, None
    return None, holder.record.thread_id


def flags(record: Any, ua: str | None) -> Sequence[str]:
    """Keep launch settings stable across the CDP connection's commands."""
    if sys.platform == "linux":
        args = ["--args", browser_launch.managed_launch_args(None, headless=not record.show_window)]
        if not record.show_window and ua:
            args.extend(["--user-agent", ua])
        return [*args, "--init-script", str(browser_launch.STEALTH_INIT_SCRIPT)]
    if sys.platform != "darwin":
        return ["--args", browser_launch.managed_launch_args(ua, headless=not record.show_window),
                "--init-script", str(browser_launch.STEALTH_INIT_SCRIPT)]
    return ["--init-script", str(browser_launch.STEALTH_INIT_SCRIPT)]


async def restore_copy(owner: Any, runtime: Any) -> None:
    """CDP attach ignores launch-time --state; restore privately before the first action."""
    copy = browser_launch.copy_path(runtime.record.session)
    if not runtime.record.copy_of:
        return
    if not copy.is_file():
        logger.warning("browser sign-in copy unavailable at restore")
        runtime.record = replace(runtime.record, profile_notice=_SIGNIN_MISSED)
        return
    runtime.attempt = await owner._invoke(
        owner._session_argv(runtime, ("state", "load", str(copy))), timeout=_STATE_LOAD_TIMEOUT)
    await owner._observe_attempt(runtime)
    if runtime.attempt.returncode or runtime.attempt.timed_out or runtime.attempt.completion != "exited":
        logger.warning("browser sign-in copy could not be restored: completion=%s timed_out=%s exit=%s",
                       runtime.attempt.completion, runtime.attempt.timed_out, runtime.attempt.returncode)
        raise CopyRestoreError("saved sign-in could not be restored")


def prepare_directories() -> None:
    """Make the profile root private, and drop copies a crashed backend left behind."""
    root = browser_launch.profile_root()
    copies = root / browser_launch.COPIES_DIR_NAME
    copies.mkdir(mode=0o700, parents=True, exist_ok=True)
    for folder in (root, copies):
        os.chmod(folder, 0o700)
    for stale in copies.iterdir():
        with contextlib.suppress(OSError):
            stale.unlink()


async def seed_copy(owner: Any, runtime: Any) -> None:
    """Save the holder's sign-in for this session's first launch; a miss leaves it signed out."""
    record = runtime.record
    holder = owner._sessions.get(record.copy_of)
    if holder is None:
        logger.warning("browser sign-in copy unavailable: holder missing")
        runtime.record = replace(runtime.record, profile_notice=_SIGNIN_MISSED)
        return
    target = browser_launch.copy_path(record.session)
    try:
        async with holder.command_lock:
            if (holder.record.binding is None or holder.record.terminal_state != "running"
                    or holder.chrome is None or not holder.chrome.endpoint):
                logger.warning("browser sign-in copy unavailable: holder not running")
                runtime.record = replace(runtime.record, profile_notice=_SIGNIN_MISSED)
                return
            # Read in place, never agent-browser's `state save`: it loads each visited site in a new tab of
            # the holder's browser and can stall there past its limit.
            state = await asyncio.wait_for(browser_copy_state.read(holder.chrome.endpoint), _COPY_READ_TIMEOUT)
        from host_access.browser_grant_copy import write_state
        if record.site_profile is None:
            raise RuntimeError("browser profile unavailable")
        await asyncio.to_thread(write_state, record.site_profile, target, state)
    except Exception:
        logger.warning("browser sign-in copy failed", exc_info=True)
        with contextlib.suppress(OSError):
            target.unlink(missing_ok=True)
        runtime.record = replace(runtime.record, profile_notice=_SIGNIN_MISSED)


def drop_copy(record: Any) -> None:
    """Delete this session's copy of the sign-in once it is gone."""
    if record.copy_of:
        with contextlib.suppress(OSError):
            browser_launch.copy_path(record.session).unlink()


def kept_signins_path(profile: str) -> Path:
    """Cookies from closed copies waiting for the saved profile's browser, beside it in private state."""
    return Path(f"{profile}.kept-cookies.json")


def _cookie_key(cookie: Mapping[str, Any]) -> tuple:
    return cookie.get("name"), cookie.get("domain"), cookie.get("path")


def _read_cookies(path: Path) -> list[dict]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    cookies = data.get("cookies") if isinstance(data, dict) else None
    return [cookie for cookie in cookies if isinstance(cookie, dict)] if isinstance(cookies, list) else []


def _write_cookies(path: Path, cookies: Sequence[Mapping[str, Any]]) -> None:
    if not cookies:
        path.unlink(missing_ok=True)
        return
    _write_private_json(path, {"cookies": list(cookies)})


def _write_private_json(path: Path, data: Mapping[str, Any]) -> None:
    temporary = path.with_name(f"{path.name}.tmp")
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        json.dump(data, handle)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temporary, path)


async def keep_copy_signins(owner: Any, runtime: Any) -> None:
    """Before a copy closes, keep the cookies it gained (a sign-in made there) for the saved profile.

    Cookies, never page storage: writing storage back means loading each origin, which moves the page
    of whoever is using the profile's browser. A miss loses only that copy's new sign-ins.
    """
    from host_access.browser_cdp import CdpClient
    record = runtime.record
    if not record.copy_of or runtime.chrome is None or not runtime.chrome.endpoint:
        return
    try:
        profile, _notice = await resolve_profile(record.thread_id)
        if profile is None:
            return
        async with CdpClient(runtime.chrome.endpoint, max_size=None) as cdp:
            current = (await asyncio.wait_for(cdp.call("Storage.getCookies"), browser_cdp.BROWSER_CALL_TIMEOUT)).get("cookies")
        seeded = {_cookie_key(cookie): cookie.get("value")
                  for cookie in await asyncio.to_thread(_read_cookies, browser_launch.copy_path(record.session))}
        gained = [cookie for cookie in current or () if isinstance(cookie, dict)
                  and seeded.get(_cookie_key(cookie), object()) != cookie.get("value")]
        if not gained:
            return
        from host_access.browser_grant_copy import merge
        await asyncio.to_thread(merge, profile, gained)
    except Exception:
        logger.warning("browser sign-in made on a copy could not be kept", exc_info=True)
        return
    holder = next((item for item in owner._sessions.values() if item.record.profile == profile
                   and item.chrome is not None and item.record.terminal_state == "running"), None)
    if holder is None:
        return
    # Under the lock a site clear takes, so no clear runs between reading the kept file and setCookies.
    from host_access.browser_grant_cleanup import _acquire
    try:
        await _acquire(holder.command_lock)
    except TimeoutError as exc:
        logger.warning("kept browser sign-ins wait for the next launch (%s)", type(exc).__name__)
        return
    try:
        if holder.record.terminal_state == "running" and holder.chrome is not None:
            await apply_kept_signins(holder)
    finally:
        holder.command_lock.release()


async def apply_kept_signins(runtime: Any) -> None:
    """Write kept cookies into the saved profile's browser; Storage.setCookies never navigates a page."""
    from host_access import browser_grant_copy
    from host_access.browser_cdp import CdpClient
    cookies = await asyncio.to_thread(browser_grant_copy.kept, runtime.record.profile)
    if not cookies or runtime.chrome is None:
        return
    params = [{key: cookie[key] for key in _COOKIE_PARAMS if key in cookie
               and not (key == "expires" and cookie.get("session"))} for cookie in cookies]
    try:
        async with CdpClient(runtime.chrome.endpoint, max_size=None) as cdp:
            await asyncio.wait_for(cdp.call("Storage.setCookies", cookies=params), browser_cdp.BROWSER_CALL_TIMEOUT)
    except Exception:
        logger.warning("kept browser sign-ins could not be written yet; they wait for the next launch", exc_info=True)
        return
    applied = {json.dumps(cookie, sort_keys=True) for cookie in cookies}
    try:
        await asyncio.to_thread(browser_grant_copy.forget_applied, runtime.record.profile, applied)
    except (OSError, ValueError):
        # The cookies are in the browser; a file left behind is applied again, harmlessly, next launch.
        logger.warning("applied browser sign-ins could not be cleared from the kept file", exc_info=True)


async def select_chrome(owner: Any, agent_browser: str) -> tuple[str | None, str]:
    """The Chrome agent-browser launches; with none installed, fetch agent-browser's own first."""
    chrome, source = await asyncio.to_thread(browser_cli.chrome_executable)
    if sys.platform == "darwin":
        from host_access import browser_download
        if chrome is None:
            chrome = await asyncio.to_thread(browser_cli.downloaded_chrome_executable)
        if chrome is not None:
            try:
                return await asyncio.to_thread(browser_executables.trusted_chrome, chrome), source
            except identity.BrowserIdentityError:
                logger.info("installed Chrome could not be authenticated; using private download")
        return await browser_download.install(agent_browser, owner.socket_dir), "private-download"
    if source == "default" and await asyncio.to_thread(browser_cli.chrome_download_missing):
        # No Chrome on this Mac: agent-browser's own install fetches Chrome for Testing
        # into the person's home, with no admin step.
        install = await owner._invoke((agent_browser, "install"), timeout=browser_cli.CHROME_INSTALL_TIMEOUT)
        if install.completion != "exited" or install.timed_out or install.returncode:
            logger.warning("agent-browser install failed: completion=%s timed_out=%s exit=%s stderr=%s",
                           install.completion, install.timed_out, install.returncode, (install.stderr or "")[-500:])
            raise identity.BrowserIdentityError(
                "agent-browser could not download its browser (Chrome for Testing); "
                "try again, and tell the person if it keeps failing")
    return chrome, source
