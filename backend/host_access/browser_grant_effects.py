"""Bridge synchronous fill-grant transitions to browser cleanup."""
from __future__ import annotations

import asyncio
import logging
import threading
import time
from typing import Any, Callable

from host_access import browser_grant_records as records, browser_launch
from host_access.browser_domain import url_domain
from infra import app_loop
from infra.product_events import emit_product_event

log = logging.getLogger(__name__)
_timers: dict[str, threading.Timer] = {}
_timer_lock = threading.Lock()


def profile(item: Any) -> str:
    """Derive the same profile as the thread-owner resolver, without persisting identity."""
    return owner_profile(item.user_id)


def owner_profile(user_id: str) -> str:
    if not isinstance(user_id, str) or not browser_launch._OWNER_KEY.fullmatch(user_id):
        raise ValueError("browser owner unavailable")
    return str(browser_launch.profile_root() / user_id)


def saved_profile_used() -> bool:
    """Whether managed browsers launch on the owner's saved profile. On Linux every one starts on a throwaway profile
    (browser_session_launch.resolve_profile), so no saved profile keeps a site's sign-in between browsers."""
    from host_access import browser_session_launch
    return browser_session_launch.sys.platform != "linux"


async def session_profile(thread_id: str, profile: str | None, *, fallback: bool = False) -> str | None:
    """The owner's profile a session's grants are recorded under, for a session launching on ``profile``.

    Where browsers launch on the saved profile, that profile. On Linux, where none does, the same owner's profile
    path, so a grant's end still fences and clears the session's throwaway browser (browser_grant_cleanup). The same
    for a ``fallback`` browser, which never opens the saved profile; that profile's own clear stays owed to its next launch.
    """
    if profile is not None or (saved_profile_used() and not fallback):
        return profile
    path = await asyncio.to_thread(browser_launch.profile_dir, thread_id)
    return str(path) if path is not None else None


def arm(item: Any) -> None:
    records.arm(profile(item), item.site)


def arm_and_schedule(item: Any, expire: Callable[[str], None]) -> None:
    if item.kind != "login":
        return
    arm(item)
    try:
        start_timer(item, expire)
    except BaseException:
        end(item, lambda: None, "not_granted")
        raise


def start_timer(item: Any, expire: Callable[[str], None]) -> None:
    delay = max(0.0, item.deadline - time.monotonic())
    timer = threading.Timer(delay, expire, args=(item.id,))
    timer.daemon = True
    with _timer_lock:
        _timers[item.id] = timer
    timer.start()


def end(item: Any, commit: Callable[[], Any], cause: str, *, schedule: bool = True) -> None:
    """Make the site PENDING, commit the grant end, then schedule its clear; ``cause`` names why it ended."""
    if item.kind != "login":
        commit()
        return
    target = profile(item)
    domain = url_domain(item.site)
    records.end(target, item.site, counted=False)
    try:
        commit()
    except Exception as exc:
        assert domain is not None
        records.release(target, domain)
        log.warning("saved-login grant end failed for %s (%s)", domain, type(exc).__name__)
        raise
    records.drop_grant(target, item.site)
    with _timer_lock:
        timer = _timers.pop(item.id, None)
    if timer is not None:
        timer.cancel()
    assert domain is not None
    if schedule:
        _schedule_clear(target, domain, cause)


def stage_site_end(db: Any, user_id: str, site: str, cause: str, *, defer: bool = False) -> Callable[[], None]:
    """Journal a scope end before commit and schedule its clear only after commit."""
    from infra import write_effects

    target = owner_profile(user_id)
    domain = url_domain(site)
    records.end(target, site, counted=False)
    assert domain is not None
    def clear() -> None:
        _schedule_clear(target, domain, cause)
    if not defer:
        write_effects.after_commit(db, clear)
    return clear


def _schedule_clear(target: str, domain: str, cause: str) -> None:
    try:
        app_loop.submit(_clear(target, domain, cause))
    except app_loop.AppLoopUnavailable:
        # No session can be served without the app loop; the record stays PENDING for launch.
        records.release(target, domain)
        log.warning("site clear awaits browser startup for %s", domain)
        emit_product_event("browser_signout", "site_clear", properties={"outcome": "deferred", "cause": cause})


async def _clear(target: str, domain: str, cause: str) -> None:
    from host_access.browser_grant_cleanup import clear_running
    from host_access.processes import PROCESS_OWNER
    await clear_running(PROCESS_OWNER.browser_sessions(), target, domain, cause)
