"""Browser-pane operations on the composed browser session owner."""
from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass
from functools import partial
from typing import Awaitable, Callable

from host_access import browser_cdp, browser_cli, browser_clipboard, browser_control, browser_file_chooser, browser_login_capture, browser_page_metadata, browser_pane_state, browser_screencast, browser_step_lifecycle, browser_text_fields
from host_access.browser_cdp_targets import is_settings_page
from host_access.processes import PROCESS_OWNER

__all__ = ["HISTORY_ACTIONS", "PaneAppearance", "before_person_input", "clear_page_endpoint", "clipboard_undo", "clipboard_paste", "clipboard_selection", "go", "is_open", "key_event", "match_pane", "mouse_event", "open_url", "page_info", "page_target", "password_probe", "screencast", "session_identity", "watch_file_chooser", "watch_page_metadata"]

HISTORY_ACTIONS = frozenset({"back", "forward", "reload"})
log = logging.getLogger(__name__)
_page_endpoints: dict[tuple[str, str], str] = {}
# A pane has one lookup under way at most: one whoever asks can share, or one that began before a change, which the next waits for.
_page_lookups: dict[tuple[str, str], asyncio.Task[str]] = {}
_outdated_lookups: dict[tuple[str, str], asyncio.Task[str]] = {}


@dataclass(frozen=True)
class PaneAppearance:
    """The pane's size in CSS pixels, its pixel density and CORSIA's resolved theme."""

    width: int
    height: int
    scale: float
    scheme: str

    @classmethod
    def parse(cls, data: dict) -> PaneAppearance | None:
        """Accept only a screen-sized pane and a light or dark theme."""
        numbers = [data.get(key) for key in ("width", "height", "scale")]
        if not all(isinstance(value, (int, float)) and not isinstance(value, bool) for value in numbers):
            return None
        width, height, scale = (float(value) for value in numbers if isinstance(value, (int, float)))
        if not (200 <= width <= 7680 and 150 <= height <= 4320 and 1 <= scale <= 4):
            return None
        if data.get("scheme") not in {"light", "dark"}:
            return None
        return cls(int(width), int(height), round(scale, 2), data["scheme"])


async def watch_targets(thread_id: str, notify: Callable[[], None], known: list[set[str] | None]) -> None:
    """Observe tab lifecycle while a pane is connected.

    Only page targets count: frames and workers (a captcha's, say) come and go constantly, and
    each notice restarts the pane's streams. Chrome replays existing targets before it answers
    discovery; those seed the known pages without a notice. `known` outlives one connection, so
    a reconnect whose replay differs from the pages last seen notifies once: a tab opened or
    closed while the watch was down. The page a site clear reads in Chrome's settings never counts.
    """
    from host_access.browser_session_commands import browser_endpoint
    # A pane that leaves cancels this watch mid-read; cancelling a running command resets the shared session.
    endpoint = await asyncio.shield(browser_endpoint(PROCESS_OWNER.browser_sessions(), thread_id))
    async with browser_cdp.CdpClient(endpoint) as cdp:
        discovery = await cdp.send("Target.setDiscoverTargets", discover=True)
        discovering = False
        seen = known[0]
        pages: set[str] = set()
        while True:
            event = json.loads(await cdp.socket.recv())
            if event.get("id") == discovery:
                discovering = True
                if seen is not None and pages != seen:
                    notify()
                known[0] = pages
                continue
            method = event.get("method")
            params = event.get("params") if isinstance(event.get("params"), dict) else {}
            target = params.get("targetInfo")
            info = target if isinstance(target, dict) else {}
            if method == "Target.targetCreated" and info.get("type") == "page" and not is_settings_page(info):
                pages.add(info.get("targetId"))
            elif method == "Target.targetDestroyed" and params.get("targetId") in pages:
                pages.discard(params.get("targetId"))
            else:
                continue
            if discovering:
                notify()


async def watch_page_metadata(thread_id: str, connection_token: str, report: Callable[[dict], Awaitable[None]]) -> None:
    """Forward metadata and retain matching origins already seen by this pane."""
    async def report_metadata(message: dict) -> None:
        from host_access import browser_grant_records
        await browser_grant_records.observe_session(PROCESS_OWNER.browser_sessions().site_profile(thread_id), message.get("url"))
        await report(message)

    await browser_page_metadata.watch_page_metadata(await _page_endpoint(thread_id, connection_token, "This page couldn't be checked"), report_metadata)


async def watch_file_chooser(thread_id: str, connection_token: str, report: Callable[[dict], None]) -> None:
    """Offer the person their own device's picker when this pane's page asks for a file."""
    await browser_file_chooser.watch(thread_id, await _page_endpoint(thread_id, connection_token, "This page couldn't be checked"), report)


def clear_page_endpoint(thread_id: str, connection_token: str) -> None:
    """Forget this pane's page. A lookup under way may answer from before the change, so nobody who asks from now on shares it."""
    pane = (thread_id, connection_token)
    _page_endpoints.pop(pane, None)
    if (lookup := _page_lookups.pop(pane, None)) is not None:
        _outdated_lookups[pane] = lookup


async def is_open(thread_id: str) -> bool:
    return await PROCESS_OWNER.browser_sessions().has_session(thread_id)


async def screencast(thread_id: str, connection_token: str, deliver: Callable[[str], object]) -> None:
    """Show the shared page in this pane until it leaves, restarting after each page-metrics change."""
    endpoint = await _page_endpoint(thread_id, connection_token, "This page couldn't be shown")
    cast = browser_screencast.PaneScreencast(endpoint, deliver)
    browser_pane_state.screencast_started(thread_id, connection_token, cast)
    try:
        await cast.run()
    finally:
        browser_pane_state.screencast_ended(thread_id, connection_token, cast)


def session_identity(thread_id: str) -> str | None:
    """Read the current runtime identity alongside a pane's page observation."""
    return PROCESS_OWNER.browser_sessions().session_identity(thread_id)


async def password_probe(thread_id: str, connection_token: str,
                         known: browser_pane_state.KnownNodes) -> browser_cdp.PasswordProbe:
    """Probe the shared page for a password field over this pane's page endpoint."""
    endpoint = await _page_endpoint(thread_id, connection_token, browser_control.PAGE_CHECK_FAILED)
    return await browser_cdp.page_password_probe(endpoint, known)


def page_target(thread_id: str, connection_token: str) -> str | None:
    """The page target this pane shows and sends input to, None until it has found it."""
    return _page_endpoints.get((thread_id, connection_token))


async def text_fields(thread_id: str, connection_token: str, width: float, height: float,
                      reveal: browser_text_fields.Reveal = None) -> tuple[list[dict], tuple[object, object] | None]:
    endpoint = await _page_endpoint(thread_id, connection_token, "This page couldn't be checked")
    return await browser_text_fields.probe_fields(endpoint, width, height, reveal)


async def _page_endpoint(thread_id: str, connection_token: str, error: str) -> str:
    """This pane's page target, from the same resolver as the agent's commands, kept for the connection."""
    pane = (thread_id, connection_token)
    while (outdated := _outdated_lookups.get(pane)) is not None:
        await asyncio.wait({outdated})
    if (cached := _page_endpoints.get(pane)) is not None:
        return cached
    if (lookup := _page_lookups.get(pane)) is None:  # the pane's streams start together, and share one
        lookup = _page_lookups[pane] = asyncio.create_task(PROCESS_OWNER.browser_sessions().page_endpoint(thread_id))
        lookup.add_done_callback(partial(_keep_lookup, pane))
    try:
        # A pane that leaves cancels its relay mid-read; cancelling a running command resets the shared session.
        return await asyncio.shield(lookup)
    except browser_cdp.BrowserSessionError as exc:
        raise browser_cdp.BrowserSessionError(error) from exc


def _keep_lookup(pane: tuple[str, str], lookup: asyncio.Task[str]) -> None:
    """Keep what a lookup found for its pane, unless it failed or the pane has been told to forget it since."""
    failed = lookup.cancelled() or lookup.exception() is not None
    if _outdated_lookups.get(pane) is lookup:
        del _outdated_lookups[pane]
    elif _page_lookups.get(pane) is lookup:
        del _page_lookups[pane]
        if not failed:
            _page_endpoints[pane] = lookup.result()


async def before_person_input(thread_id: str, kind: object, event: dict, connection_token: str) -> None:
    """Before their input reaches the page: look for a password field as they type, and hand a submitted login to its holder."""
    if kind == "clipboard_paste" or kind == "input_keyboard" and event.get("eventType") in {"keyDown", "rawKeyDown"}:
        browser_control.person_typing(thread_id, pasting=kind == "clipboard_paste")
    if not browser_login_capture.is_submit(kind, event):
        return
    try:
        if (identity := session_identity(thread_id)) is None:
            return
        endpoint = await _page_endpoint(thread_id, connection_token, browser_control.PAGE_CHECK_FAILED)
    except Exception:
        # The capture never stops the person's input; the input's own delivery reports an unreachable page.
        log.info("saved-login capture couldn't find the pane's page")
        return
    await browser_login_capture.person_submit(thread_id, browser_login_capture.session_key(thread_id, identity), endpoint,
                                              partial(_open_submit_step, thread_id))


async def _open_submit_step(thread_id: str) -> None:
    """With no step held, let a shown password field open its step from a pane probe, as an agent probe would.

    A sign-in the person does alone has no agent command to probe its password page, so its submit does.
    """
    if browser_step_lifecycle.has_step(thread_id) or not (sources := browser_pane_state.pane_probes(thread_id)):
        return
    source = sources[0]
    result = await source.probe({})
    session = source.session() if source.session is not None else None
    if source.session is not None and session is None:
        return  # the session ended; its own teardown settles any step
    # Shielded: a deadline that lands mid-write must not cancel a row the lifecycle hasn't published yet.
    await asyncio.shield(browser_step_lifecycle.step_event(
        thread_id, browser_step_lifecycle.Event("probe", result, session=session), observer=source.observer))


async def mouse_event(thread_id: str, event: dict, connection_token: str) -> None:
    """Deliver mouse and wheel input in order with pane keyboard events."""
    endpoint = await _page_endpoint(thread_id, connection_token, "This page couldn't receive pointer input")
    await browser_cdp.dispatch_mouse_event(endpoint, event)


async def key_event(thread_id: str, event: dict, connection_token: str) -> None:
    """Deliver person keyboard input to the shared page with CDP modifier bits intact."""
    endpoint = await _page_endpoint(thread_id, connection_token, "This page couldn't receive keyboard input")
    await browser_cdp.dispatch_key_event(endpoint, event)


async def clipboard_selection(thread_id: str, connection_token: str, cut: bool) -> str:
    endpoint = await _page_endpoint(thread_id, connection_token, "This page couldn’t be copied")
    return await browser_clipboard.clipboard_selection(endpoint, cut)


async def clipboard_paste(thread_id: str, connection_token: str, text: str) -> None:
    endpoint = await _page_endpoint(thread_id, connection_token, "This page couldn’t receive pasted text")
    await browser_clipboard.clipboard_paste(endpoint, text)


async def clipboard_undo(thread_id: str, connection_token: str) -> None:
    endpoint = await _page_endpoint(thread_id, connection_token, "This page couldn’t undo the cut")
    await browser_clipboard.clipboard_undo(endpoint)


async def open_url(thread_id: str, url: str, connection_token: str | None = None) -> str:
    """Open a pane URL: a connected pane navigates the open browser; without one, only a new session starts."""
    return await PROCESS_OWNER.browser_sessions().run(
        thread_id, ("open", url), session="new" if connection_token is None else "existing", pane=True,
    )


async def page_info(thread_id: str) -> tuple[str | None, str | None]:
    """Return the page URL and title for a pane label, without retaining either server-side."""
    owner = PROCESS_OWNER.browser_sessions()
    url = await owner.run(thread_id, ("get", "url"), session="existing", pane=True)
    title = await owner.run(thread_id, ("get", "title"), session="existing", pane=True)
    return browser_cli.rendered_field(url, "url"), browser_cli.rendered_field(title, "title")


async def go(thread_id: str, action: str) -> str:
    """Go back, forward or reload in the open browser, for a connected pane."""
    if action not in HISTORY_ACTIONS:
        raise ValueError(f"unknown browser action: {action}")
    return await PROCESS_OWNER.browser_sessions().run(thread_id, (action,), session="existing", pane=True)


async def match_pane(thread_id: str, appearance: PaneAppearance) -> None:
    """Show the open browser's page at the pane's size, pixel density and CORSIA theme."""
    # Every pane on this thread shows the one shared page, so each captures at the new size from the
    # restart that follows the viewport command and sends the resized picture at once.
    # Size the JPEG to the pane's physical pixels; compact layouts use smaller JPEGs.
    browser_pane_state.capture_at(thread_id, round(appearance.width * appearance.scale),
                               round(appearance.height * appearance.scale), compact=appearance.width <= 480)
    owner = PROCESS_OWNER.browser_sessions()
    for args in (("set", "viewport", str(appearance.width), str(appearance.height), f"{appearance.scale:g}"),
                 ("set", "media", appearance.scheme)):
        result = await owner.run(thread_id, args, session="existing", pane=True)
        if result.startswith("Error:"):
            raise browser_cdp.BrowserSessionError(result)
