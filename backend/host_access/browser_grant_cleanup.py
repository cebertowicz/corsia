"""Clear a granted site from every browser holding it, and fail closed when that can't be confirmed."""
from __future__ import annotations

import asyncio
import logging
from functools import partial
from typing import TYPE_CHECKING, Any, NamedTuple, Sequence

from host_access import browser_grant_copy, browser_grant_effects, browser_grant_records as records
from host_access import browser_launch, browser_site_clear
from host_access.browser_cli import CommandResult
from host_access.browser_session_state import COMMAND_TIMEOUT, BrowserSessionError
from infra.product_events import emit_product_event

if TYPE_CHECKING:
    from host_access.browser_tab_history import Tabs

log = logging.getLogger(__name__)
LAUNCH = "launch"  # the end cause of a clear owed at launch: a restart, or an earlier clear that did not finish


class PendingClearError(RuntimeError):
    """A pending site's launch-time clear did not complete."""


class _Superseded(RuntimeError):
    """A newer end or origin arrived while the site was cleared."""


def require_unfenced(runtime: Any, *, pane: bool = False) -> None:
    """Refuse an agent command on a browser holding a profile whose site is being cleared.

    The person's own pane commands are never fenced.
    """
    if not pane and records.fenced(runtime.record.site_profile):
        raise BrowserSessionError("browser session unavailable")


async def _emit(outcome: str, cause: str, *, watched: bool | None = None) -> None:
    """``watched``, on a finished clear: whether Chrome's own list was read in full and, when a running browser was
    cleared, the frame watch read every frame it saw."""
    properties = {"outcome": outcome, "cause": cause}
    if watched is not None:
        properties["frames"] = "watched" if watched else "partly_watched"
    await asyncio.to_thread(emit_product_event, "browser_signout", "site_clear", properties=properties)


async def _clear_site(runtime: Any, endpoint: str, sites: list[str], origins: tuple[str, ...],
                      keys: tuple[str, ...], tabs: Tabs | None = None) -> bool:
    """One clear for all the recorded addresses of one domain, so each recorded key is deleted by once.

    A hidden browser CORSIA started is also asked what it holds for the site; the result says whether it was asked and
    answered in full. In a shown window the person would see the page that takes.
    """
    ask = runtime.chrome is not None and not runtime.record.show_window
    options: dict[str, Any] = {"recorded_origins": (*sites[1:], *origins), "recorded_keys": keys, "ask_chrome": ask, "tabs": tabs}
    listed = await browser_site_clear.clear(endpoint, sites[0], **{name: value for name, value in options.items() if value})
    if runtime.chrome is not None:  # CORSIA started it, with the store of this file off
        folder = runtime.record.profile or runtime.chrome.temporary_profile
        await asyncio.to_thread(browser_launch.delete_page_reports, folder)
    return ask and listed


def _log_frames(domain: str, watched: bool) -> None:
    if not watched:
        log.warning("site clear for %s finished as partly watched", domain)  # below WARNING isn't kept


async def recover_launch(runtime: Any) -> None:
    """Clear PENDING sites before a saved-profile launch serves any command."""
    profile = runtime.record.profile
    if not profile:
        return
    try:
        for domain, (sites, generation) in (await asyncio.to_thread(records.pending, profile)).items():
            await asyncio.to_thread(browser_grant_copy.drop, profile, domain)
            known = tuple(await asyncio.to_thread(records.origins, profile, domain))
            keys, _ = await asyncio.to_thread(records.frames, profile, domain)
            watched = await _clear_site(runtime, runtime.chrome.endpoint, sites, known, keys)
            if not await asyncio.to_thread(records.complete, profile, domain, generation):
                raise _Superseded("site clear superseded")
            _log_frames(domain, watched)
            await _emit("cleared", LAUNCH, watched=watched)
    except Exception as exc:
        log.warning("site clear at launch failed (%s)", type(exc).__name__)
        await _emit("superseded" if isinstance(exc, _Superseded) else "clear_failed", LAUNCH)
        raise PendingClearError("browser session unavailable") from exc


async def _acquire(lock: asyncio.Lock) -> None:
    await asyncio.wait_for(lock.acquire(), COMMAND_TIMEOUT)


async def _endpoint(owner: Any, runtime: Any) -> str | None:
    """The running browser's endpoint to clear, or None when the session runs no browser yet.

    CORSIA launches Chrome itself only on macOS (browser_session_launch.start_chrome); elsewhere agent-browser's
    daemon launches it, so its endpoint is read from the daemon, under the locks the clear holds.
    """
    if runtime.chrome is not None:
        if not runtime.chrome.endpoint:
            raise RuntimeError("browser endpoint unavailable")
        return runtime.chrome.endpoint
    if browser_grant_effects.saved_profile_used():
        return None
    if runtime.record.binding is None:
        # Never observed is not never started: a launch whose observation failed may have loaded the site.
        if runtime.attempt is None:
            return None
        raise BrowserSessionError("browser endpoint unavailable")
    # A dead daemon's command could start a new, unbound browser on the session; read only from a live one.
    if not (await owner._observe(runtime)).alive:
        raise BrowserSessionError("browser endpoint unavailable")
    from host_access import browser_cdp

    async def run(args: Sequence[str], timeout: float) -> CommandResult:
        result: CommandResult = await owner._invoke(owner._session_argv(runtime, args), timeout=timeout)
        return result
    return await browser_cdp.browser_endpoint(run, "browser endpoint unavailable")


async def _clear_runtime(owner: Any, runtime: Any, sites: list[str], origins: tuple[str, ...],
                         keys: tuple[str, ...] = (), tabs: Tabs | None = None) -> tuple[bool, bool]:
    """Whether a running browser was cleared, and what _clear_site says of Chrome's list."""
    from host_access.browser_session_commands import require_settled
    await _acquire(runtime.action_lock)
    try:
        await _acquire(runtime.command_lock)
        try:
            require_settled(runtime)
            endpoint = await _endpoint(owner, runtime)
            if endpoint is None:
                from host_access.browser_session_launch import drop_copy
                drop_copy(runtime.record)
                return False, False
            return True, await _clear_site(runtime, endpoint, sites, origins, keys, tabs)
        finally:
            runtime.command_lock.release()
    finally:
        runtime.action_lock.release()


async def _close_failed(owner: Any, runtime: Any, cause: str) -> bool:
    """Close a browser whose clear failed, terminating Chrome if the close is not confirmed."""
    # A close that can't be confirmed stops the browser's leftovers and drops it; runtime.leftover says
    # whether any part is still running, and only a browser confirmed gone lowers the fence.
    try:
        result = await asyncio.wait_for(owner._close_one(runtime), COMMAND_TIMEOUT)
        if result is None and not runtime.leftover:
            await _emit("browser_closed", cause)
            return True
        log.warning("browser close after a failed site clear was not confirmed (%s)",
                    "leftover" if result is None else type(result).__name__)
    except Exception as exc:
        log.warning("browser close after a failed site clear was not confirmed (%s)", type(exc).__name__)
    if runtime.leftover:
        return False
    # Cancellation propagates: the caller then keeps the record and fence, so commands stay refused.
    try:
        if runtime.chrome is not None:
            await asyncio.wait_for(runtime.chrome.close(), COMMAND_TIMEOUT)
        if await asyncio.wait_for(owner._close_one(runtime), COMMAND_TIMEOUT) is None and not runtime.leftover:
            await _emit("browser_closed", cause)
            return True
    except Exception as exc:
        log.warning("browser termination after a failed site clear failed (%s)", type(exc).__name__)
    return False


async def _holders(owner: Any, profile: str) -> tuple[Any, ...]:
    async with owner._owner_lock:
        return tuple(runtime for runtime in owner._sessions.values() if runtime.record.site_profile == profile)


def _may_hold_browser(runtime: Any) -> bool:
    """False only for a session whose browser was never started, as after a command the fence refused."""
    from host_access.browser_session_launch import not_started
    return runtime.record.terminal_state != "running" or runtime.chrome is not None or not not_started(runtime)


async def lift_stranded_fence(owner: Any, runtime: Any, *, pane: bool = False) -> None:
    """Before a fresh saved-profile browser starts, lower a fence that no running browser holds.

    The fence keeps agents off the profile's running browsers while a site is cleared from them. A failed clear
    keeps it up while a browser on the profile can't be confirmed closed; once none holds the profile it guards
    nothing. The launch this runtime is about to make stops or refuses any leftover on the profile
    (close_orphans: BrowserProfileInUse names a live one) and clears every PENDING site before its first
    command (recover_launch), and a copy can't start without a running holder. A runtime whose
    close failed or finished late is reaped first, so it no longer holds the profile, and a session whose browser
    hasn't started holds nothing. Lowered only for a domain still PENDING, whose clear is still owed to that launch,
    and never for the person's own pane commands, which no fence stops.
    Where no browser launches on the saved profile (Linux), a throwaway whose daemon hasn't started yet holds no
    site, so it may lower it the same way; one already started may still hold the site, and agent-browser's daemon,
    not CORSIA, launched its Chrome, so its binding, not runtime.chrome, says it started.
    """
    profile = runtime.record.site_profile
    if browser_grant_effects.saved_profile_used():
        fresh = runtime.record.profile == profile
    else:
        fresh = not runtime.record.copy_of and runtime.record.binding is None
    if (pane or not profile or not fresh or runtime.chrome is not None
            or runtime.attempt is not None or not records.fenced(profile)):
        return
    from host_access.browser_session_reap import reap_ended
    for other in await _holders(owner, profile):
        if other is not runtime:
            await reap_ended(owner, other)
    async with owner._grant_cleanup_lock:
        if any(other is not runtime and _may_hold_browser(other) for other in await _holders(owner, profile)):
            return
        lifted = records.lift(profile, await asyncio.to_thread(records.pending, profile))
    if lifted:
        log.info("site-clear fence lowered with no browser on the profile; the launch clears %d site(s) first", len(lifted))


async def clear_running(owner: Any, profile: str, domain: str, cause: str) -> None:
    """Clear one ended grant's site; release its fence unless a browser can't be confirmed closed."""
    async with owner._grant_cleanup_lock:
        release = False
        try:
            release = await _clear_running(owner, profile, domain, cause)
        except Exception as exc:
            log.warning("site clear failed for %s (%s)", domain, type(exc).__name__)
            await _emit("clear_failed", cause)
            release = True
            for runtime in await _holders(owner, profile):
                release = await _close_failed(owner, runtime, cause) and release
        finally:
            if release:
                records.release(profile, domain)


async def _frames_written(runtime: Any, domain: str) -> bool:
    """Wait until the frames this browser showed are in the record; whether it was watched and none is unanswered.

    Only a browser CORSIA launched is watched (_endpoint says where it launches one).
    """
    frames = runtime.chrome and runtime.chrome.frames
    return bool(frames and await frames.written(domain))


async def _tabs_shown(runtime: Any, profile: str, domain: str) -> frozenset[str] | None:
    """The open tabs a watched browser showed the site in, or None if the watch may have missed one."""
    if not await _frames_written(runtime, domain):
        return None
    shown: frozenset[str] | None = runtime.chrome.frames.tabs.of(domain)  # before the read: a lost connection empties it
    return shown if (await asyncio.to_thread(records.frames, profile, domain))[1] else None


class _Holder(NamedTuple):
    """What the clear came to in one of the browsers holding the site."""
    cleared: bool  # False too when no browser was running
    whole: bool = False  # whether all the site's frames saved in it was known
    closed: bool | None = None  # after a clear that failed, whether the browser was confirmed closed


async def _clear_holder(owner: Any, runtime: Any, profile: str, domain: str, cause: str, sites: list[str],
                        origins: tuple[str, ...], keys: tuple[str, ...]) -> _Holder:
    tabs = partial(_tabs_shown, runtime, profile, domain) if runtime.chrome and runtime.chrome.frames else None
    try:
        cleared, listed = await _clear_runtime(owner, runtime, sites, origins, keys, tabs)
        # A frame seen while it was cleared is recorded before complete, which then keeps the record.
        return _Holder(cleared, cleared and await _frames_written(runtime, domain) and listed)
    except Exception as exc:
        log.warning("site clear failed for %s (%s)", domain, type(exc).__name__)
        await _emit("clear_failed", cause)
        return _Holder(False, closed=await _close_failed(owner, runtime, cause))


async def _clear_running(owner: Any, profile: str, domain: str, cause: str) -> bool:
    """Clear every running holder; keep the record unless all were cleared. False keeps the fence."""
    for runtime in await _holders(owner, profile):
        await _frames_written(runtime, domain)
    entry = (await asyncio.to_thread(records.pending, profile)).get(domain)
    if entry is None:
        return True  # A newer clear or a launch already cleared it.
    sites, generation = entry
    origins = tuple(await asyncio.to_thread(records.origins, profile, domain))
    keys, _ = await asyncio.to_thread(records.frames, profile, domain)
    await asyncio.to_thread(browser_grant_copy.drop, profile, domain)
    holders = await _holders(owner, profile)
    async with asyncio.TaskGroup() as group:  # side by side, so the wait inside each clear is spent once
        tasks = [group.create_task(_clear_holder(owner, runtime, profile, domain, cause, sites, origins, keys))
                 for runtime in holders]
    results = [task.result() for task in tasks]
    if failed := [result for result in results if result.closed is not None]:
        return all(result.closed for result in failed)  # The record stays for the next launch.
    holder_cleared = any(result.cleared and runtime.record.profile == profile
                         for runtime, result in zip(holders, results, strict=True))
    known = [result.whole for result in results if result.cleared]
    if not holder_cleared and browser_grant_effects.saved_profile_used():
        await _emit("deferred", cause)  # No saved-profile browser is running; its next launch clears.
        return True
    # Every browser that held the site is cleared, and no saved profile keeps it unrun (or its browser was cleared).
    completed = await asyncio.to_thread(records.complete, profile, domain, generation)
    watched = bool(known) and all(known)
    _log_frames(domain, watched)
    await _emit("cleared" if completed else "superseded", cause, watched=watched)
    return True
