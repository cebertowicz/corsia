"""Clear one site's browser data using the origins CDP can identify.

Every page that shows the site closes, another site's page with one of its frames included. Other pages stay open.
Closed origins are cleared when they were recorded or have a matching cookie, and a closed frame's saved data when its
storage key was recorded. Asked to, the clear also reads Chrome's own list of what it holds for the site and deletes that.
"""
from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from host_access import browser_cdp, browser_stored_sites
from host_access.browser_cdp_targets import SETTINGS_PAGE
from host_access.browser_domain import registrable_domain, url_domain
from host_access.browser_session_state import CdpCallError

if TYPE_CHECKING:
    from host_access.browser_tab_history import Tabs

log = logging.getLogger(__name__)

# Chrome for Testing 152.0.7977.75, disposable profile: Storage.setCookies filled
# 25 domains x 180 cookies with 4,000-byte values. Chrome kept 3,296 plain cookies
# (its global limit), yielding a ~13.96 MB getCookies reply (~4,237 bytes/cookie).
# With 25 partitions added, 3,346 cookies (50 partitioned) yielded ~14.18 MB.
# 32 MiB covers the full plain jar plus roughly 4,000 full-size partitioned cookies.
SITE_CLEAR_MAX_MESSAGE = 32 * 1024 * 1024
# Chrome's exact words, which test_browser_site_clear_frames_e2e pins on real Chrome. Any other refusal, or new words
# after a Chrome update, means the page or frame couldn't be read, and the clear fails.
# A frame with no storage key (a sandboxed frame, a failed load) has no saved data and can read none.
NO_STORAGE = "Frame corresponds to an opaque origin and its storage key cannot be serialized"
# The page or frame went away before the call reached it.
GONE = ("No target with given id found", "Session with given id not found.",
        "Frame tree node for given frame not found")
# The deletes start no sooner than this many seconds after the site's scripts were stopped, to give work they had
# already started time to finish. One second is a chosen cost, not a measured threshold: every clear keeps its browser
# busy for it. The pages that close themselves in test_browser_site_clear_frames_e2e run against it.
DELETE_WAIT = 1.0
# A storage key put together from Chrome's list in a form Chrome doesn't use.
NO_SUCH_KEY = "Unable to deserialize storage key"
# Run in a worker: closes it and returns the function that did, or false if that function returned anything.
# "this" can't be replaced by a script; "self" can.
CLOSE = "(close => close() === undefined && close)(this.close)"
CHROMES_CLOSE = "function close() { [native code] }"


async def _call(cdp, method, *, session=None, **params):
    # Not wait_for: on Python 3.11 an answer that arrives as a caller's own limit runs out makes it drop that limit.
    async with asyncio.timeout(browser_cdp.BROWSER_CALL_TIMEOUT):
        return await cdp.call_in(session, method, **params)


def _origin(url: object, domain: str) -> str | None:
    if not isinstance(url, str):
        return None
    url = url.removeprefix("blob:")  # blob:https://site.example/<id> belongs to https://site.example
    try:
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https") or not parts.hostname or url_domain(url) != domain:
            return None
        host = parts.hostname
        if ":" in host:
            host = f"[{host}]"
        port = f":{parts.port}" if parts.port is not None else ""
        return f"{parts.scheme}://{host}{port}"
    except ValueError:
        return None


def _frames(tree: object, domain: str) -> set[str]:
    if not isinstance(tree, dict) or not isinstance(tree.get("frame"), dict):
        raise RuntimeError("frame tree could not be checked")
    frame = tree["frame"]
    origins = {origin for value in (frame.get("url"), frame.get("securityOrigin"))
               if (origin := _origin(value, domain))}
    for child in tree.get("childFrames") or ():
        origins.update(_frames(child, domain))
    return origins


def cookie_matches(cookie: object, domain: str) -> bool:
    if not isinstance(cookie, dict) or not isinstance(cookie.get("domain"), str):
        return False
    host = cookie["domain"].lstrip(".").rstrip(".").lower()
    return bool(host) and registrable_domain(host) == domain


def _cookie_origins(cookies: list[dict]) -> set[str]:
    """Every host that holds one of the site's cookies is a host whose saved data is deleted."""
    hosts = {cookie["domain"].lstrip(".").rstrip(".").lower() for cookie in cookies}
    return {f"{scheme}://{host}" for host in hosts for scheme in ("http", "https")}


async def _cookies(cdp, domain: str) -> list[dict]:
    cookies = (await _call(cdp, "Storage.getCookies")).get("cookies")
    if not isinstance(cookies, list):
        raise RuntimeError("cookie read did not return a list")
    return [cookie for cookie in cookies if cookie_matches(cookie, domain)]


async def _targets(cdp, kinds: tuple[str, ...] = ("page", "iframe")) -> dict[str, dict]:
    """By default the open pages, and the frames that run in a process of their own, which no page's frame tree lists."""
    targets = (await _call(cdp, "Target.getTargets")).get("targetInfos")
    if not isinstance(targets, list):
        raise RuntimeError("target read did not return a list")
    rows = [row for row in targets if isinstance(row, dict) and row.get("type") in kinds]
    if not all(isinstance(row.get("targetId"), str) for row in rows):
        raise RuntimeError("page has no target id")
    return {row["targetId"]: row for row in rows}


async def _attach(cdp, target_id: str) -> str:
    session = (await _call(cdp, "Target.attachToTarget", targetId=target_id, flatten=True)).get("sessionId")
    if not isinstance(session, str):
        raise RuntimeError("page attachment failed")
    return session


async def _storage_key(cdp, session: str, frame: str) -> str | None:
    """Whose saved data the frame uses, like "https://frame.example/^0https://page.example"; None when it has none."""
    try:
        key = (await _call(cdp, "Storage.getStorageKeyForFrame", session=session, frameId=frame)).get("storageKey")
    except CdpCallError as exc:
        if exc.reason != NO_STORAGE:
            raise
        return None
    if not isinstance(key, str):
        raise RuntimeError("frame storage key could not be read")
    return key


@dataclass
class _Shown:
    """What is open of the site: in one page or frame, or in the whole browser."""

    origins: set[str] = field(default_factory=set)
    storage_keys: set[str] = field(default_factory=set)
    # The pages that show it, each with its frames of the site that run in a process of their own.
    pages: dict[str, set[str]] = field(default_factory=dict)
    session: str | None = None  # a page that doesn't show it; for one page, that page's session
    # Each page or frame with a document of the site in it, and the session on it, which stays open until it is gone.
    sessions: dict[str, str] = field(default_factory=dict)


async def _read(cdp, target: dict, domain: str) -> _Shown:
    """What one page or frame shows of the site. Raises when one that is still there can't be read."""
    shown, target_id, url = _Shown(), target["targetId"], target.get("url")
    if origin := _origin(url, domain):
        shown.origins.add(origin)
    named = isinstance(url, str) and url.startswith(("http://", "https://"))
    if target["type"] == "iframe" and named and not shown.origins:
        return shown  # a frame at an http address belongs to that address, here another site's
    try:
        shown.session = await _attach(cdp, target_id)
        if target["type"] == "page":
            tree = await _call(cdp, "Page.getFrameTree", session=shown.session)
            shown.origins |= _frames(tree.get("frameTree"), domain)
        # Any other address doesn't say whose document it is. One the site moved to about:blank, or opened there,
        # keeps the site's saved data, and only its storage key still names the site.
        if target["type"] == "iframe" or not named:
            key = await _storage_key(cdp, shown.session, target_id)
            if key and (origin := _origin(key.split("^")[0], domain)):
                shown.origins.add(origin)
                shown.storage_keys.add(key)
    except (CdpCallError, TimeoutError) as exc:
        # A page that has gone gives no answer. Its address still says whose it was. A frame or a blank page that gives
        # no answer fails the clear.
        unknown = isinstance(exc, TimeoutError) and not (named and target["type"] == "page")
        if unknown or not await _went_away(cdp, target_id, exc):
            raise
        shown.session = None
    return shown


async def _look(cdp, domain: str) -> _Shown:
    """Everything open of the site, and the session of one default-profile page that doesn't show it, if any."""
    contexts = (await _call(cdp, "Target.getBrowserContexts")).get("browserContextIds")
    if not isinstance(contexts, list):
        raise RuntimeError("browser contexts could not be read")
    targets = await _targets(cdp)
    found, others = _Shown(), {}
    # Frames first, so a page that gives no answer doesn't hold up reading its frames.
    for target_id, target in sorted(targets.items(), key=lambda item: item[1]["type"] != "iframe"):
        shown = await _read(cdp, target, domain)
        if shown.origins:
            found.origins |= shown.origins
            found.storage_keys |= shown.storage_keys
            if shown.session:
                found.sessions[target_id] = shown.session
            row: dict | None = target
            frames: set[str] = set()
            while row is not None and row["type"] == "iframe":  # up through the frames around it to its page
                frames.add(row["targetId"])
                row = targets.get(row.get("parentId", ""))
            if row is not None:
                found.pages.setdefault(row["targetId"], set()).update(frames)
        elif target["type"] == "page" and shown.session and target.get("browserContextId") not in contexts:
            others[target_id] = shown.session  # getBrowserContexts lists only created contexts; this is the default's
    found.session = next((session for target_id, session in others.items() if target_id not in found.pages), None)
    return found


async def _went_away(cdp, target_id: str, exc: Exception) -> bool:
    """Whether a call failed because its page, frame or worker went away. One still listed didn't."""
    if isinstance(exc, CdpCallError) and exc.reason not in GONE:
        return False
    return target_id not in await _targets(cdp, ("page", "iframe", "shared_worker", "service_worker"))


async def _end_worker(cdp, session: str) -> None:
    """End a worker and the ones it started. Chrome can't turn a worker's scripts off, so the worker closes itself.

    A worker's script can put another close() in Chrome's place, and calling that ends nothing. So the call returns
    the function it called, which Chrome describes, and any but Chrome's own fails the clear. The function must also
    return nothing: Chrome describes other built-in functions named close, such as a stream's, in the same words.

    A worker that gives no answer fails the clear, even one that only waits for a slow response, unless it or the page
    or frame it belongs to has gone by then. Either way the deletes start no sooner than DELETE_WAIT after that.
    """
    try:
        await _end_workers_of(cdp, session)
        await _call(cdp, "Runtime.terminateExecution", session=session)
        closed = await _call(cdp, "Runtime.evaluate", session=session, expression=CLOSE)
    except CdpCallError as exc:
        if exc.reason not in GONE:
            raise
        return
    if "exceptionDetails" in closed or closed.get("result", {}).get("description") != CHROMES_CLOSE:
        raise RuntimeError("a worker of the site could not be ended")


async def _end_workers_of(cdp, session: str) -> None:
    """End the workers of one page, frame or worker. Chrome answers for them only on a session made through that one."""
    seen = len(cdp.attached)
    await _call(cdp, "Target.setAutoAttach", session=session, autoAttach=True, waitForDebuggerOnStart=False,
                flatten=True, filter=[{"type": "worker"}])
    for worker in [row["sessionId"] for row in cdp.attached[seen:] if row["parentSessionId"] == session]:
        await _end_worker(cdp, worker)


async def _stop_scripts(cdp, sessions: dict[str, str]) -> None:
    """Stop the scripts of the site's pages and frames, and end their workers, before the pages close."""
    for target_id, session in sessions.items():
        try:
            await _call(cdp, "Emulation.setScriptExecutionDisabled", session=session, value=True)  # no script starts
            await _call(cdp, "Runtime.terminateExecution", session=session)  # and one already running ends
            await _end_workers_of(cdp, session)
        except (CdpCallError, TimeoutError) as exc:
            if not await _went_away(cdp, target_id, exc):
                raise


async def _workers(cdp, domain: str, *kinds: str) -> set[str]:
    """The site's running workers of these kinds, which belong to no single page."""
    return {target_id for target_id, row in (await _targets(cdp, kinds)).items() if _origin(row.get("url"), domain)}


async def _end_shared_workers(cdp, domain: str) -> None:
    for target_id in await _workers(cdp, domain, "shared_worker"):
        try:
            await _end_worker(cdp, await _attach(cdp, target_id))
        except (CdpCallError, TimeoutError) as exc:
            if not await _went_away(cdp, target_id, exc):
                raise


async def _end_service_workers(cdp, domain: str) -> None:
    """End them and wait: Chrome lists one until its last task is over, and stops one that never ends by itself."""
    ended: set[str] = set()
    while running := await _workers(cdp, domain, "service_worker"):
        for target_id in running - ended:
            try:
                await _call(cdp, "Target.closeTarget", targetId=target_id)
            except (CdpCallError, TimeoutError) as exc:
                if not await _went_away(cdp, target_id, exc):
                    raise
        ended |= running
        await asyncio.sleep(0.02)


async def _close(cdp, page: str, frames: set[str]) -> None:
    """Close the page and wait until it and its frames are gone.

    Chrome confirms a close before the page is gone, and one still there could save its data again after the deletes.
    """
    if page in await _targets(cdp):  # it may have closed itself meanwhile
        if (await cdp.call_in(None, "Target.closeTarget", targetId=page)).get("success") is not True:
            raise RuntimeError("target close was not confirmed")
    while (frames | {page}) & (await _targets(cdp)).keys():
        await asyncio.sleep(0.02)


async def _stored(cdp, domain: str) -> browser_stored_sites.Stored | None:
    """What Chrome's settings page lists for the site, or None when it can't be read. The page is gone on return.

    It is opened at its own address, in the background: agent-browser makes any other new page its current tab.
    """
    try:
        page = (await _call(cdp, "Target.createTarget", url=SETTINGS_PAGE, background=True)).get("targetId")
    except CdpCallError:
        log.warning("Chrome's list of saved data could not be opened")
        return None
    if not isinstance(page, str):
        raise RuntimeError("the page with Chrome's list has no id")
    try:
        return await browser_stored_sites.read(cdp, await _attach(cdp, page), domain)
    except (CdpCallError, TimeoutError, browser_stored_sites.Unreadable) as exc:
        log.warning("Chrome's list of saved data could not be read (%s)", type(exc).__name__)
        return None
    finally:
        await asyncio.wait_for(_close(cdp, page, set()), browser_cdp.BROWSER_CALL_TIMEOUT)


async def _delete_listed(cdp, session: str, keys: list[str]) -> bool:
    """Delete what frames saved, by the keys made from Chrome's list; whether Chrome knew the form of every one."""
    known = True
    for key in keys:
        try:
            await _call(cdp, "Storage.clearDataForStorageKey", session=session, storageKey=key, storageTypes="all")
        except CdpCallError as exc:
            if exc.reason != NO_SUCH_KEY:
                raise
            log.warning("Chrome did not take a storage key made from its list")
            known = False
    return known


async def clear(endpoint: str, site: str, *, recorded_origins: tuple[str, ...] = (),
                recorded_keys: tuple[str, ...] = (), ask_chrome: bool = False, tabs: Tabs | None = None) -> bool:
    """Close the pages that show the site, delete its cookies and saved data, then look again.

    The tabs that stay open and showed the site before forget their history: those ``tabs`` names, or without it every one.

    ``ask_chrome`` also deletes what Chrome's settings page lists for the site, which opens that page for a moment. The
    result says whether that list was read and all of it deleted; a list that can't be read doesn't fail the clear.

    Returning means every delete succeeded, and after the last one no page or frame of the site was open, no shared or
    service worker of it was running and no cookie of it was there. Anything else raises. An unrelated response can
    still set a cookie after that last read.
    """
    from host_access import browser_tab_history  # it uses this module
    domain = url_domain(site)
    if not domain:
        raise ValueError("site has no registrable domain")
    origins = {f"{scheme}://{domain}" for scheme in ("http", "https")}
    origins.update(origin for value in (site, *recorded_origins) if (origin := _origin(value, domain)))
    async with browser_cdp.CdpClient(endpoint, max_size=SITE_CLEAR_MAX_MESSAGE) as cdp:
        origins |= _cookie_origins(await _cookies(cdp, domain))  # a closing page could take a host's last cookie along
        found = await _look(cdp, domain)
        # Network.deleteCookies and Storage.clearDataForOrigin need a page session, and closing Chrome's last tab
        # would end it, so the clear works through a page that stays open. It makes a page only when none does,
        # and leaves that page open as the browser's tab: a page opened and closed again within the clear can
        # close under a client still attaching to it, and Chrome then drops that client's pending reply, so the
        # agent's daemon waits on it for good (#3776). The page _stored opens and closes is the exception: it is at
        # Chrome's own address from the start, and the daemon attaches to no such page (the rounds test forces it).
        session = found.session
        if session is None:
            target_id = (await _call(cdp, "Target.createTarget", url="about:blank")).get("targetId")
            if not isinstance(target_id, str):
                raise RuntimeError("clear target could not be created")
            session = await _attach(cdp, target_id)
        await _stop_scripts(cdp, found.sessions)
        await _end_shared_workers(cdp, domain)
        stopped = time.monotonic()
        for page, frames in found.pages.items():
            await asyncio.wait_for(_close(cdp, page, frames), browser_cdp.BROWSER_CALL_TIMEOUT)
        await browser_tab_history.forget(cdp, domain, tabs)
        # After the pages, whose requests could start one again.
        await asyncio.wait_for(_end_service_workers(cdp, domain), browser_cdp.BROWSER_CALL_TIMEOUT)
        await asyncio.sleep(stopped + DELETE_WAIT - time.monotonic())
        stored = await _stored(cdp, domain) if ask_chrome else None  # after the wait
        cookies = await _cookies(cdp, domain)
        origins |= found.origins | _cookie_origins(cookies) | (stored.origins if stored else frozenset())
        await _call(cdp, "Network.enable", session=session)
        for cookie in cookies:
            params = {key: cookie[key] for key in ("name", "domain", "path", "partitionKey") if key in cookie}
            if not all(key in params for key in ("name", "domain", "path")):
                raise RuntimeError("cookie identity incomplete")
            await _call(cdp, "Network.deleteCookies", session=session, **params)
        for origin in sorted(origins):
            await _call(cdp, "Storage.clearDataForOrigin", session=session, origin=origin, storageTypes="all")
        keys = found.storage_keys.union(recorded_keys)
        for key in sorted(keys):
            await _call(cdp, "Storage.clearDataForStorageKey", session=session, storageKey=key, storageTypes="all")
        listed = stored is not None and await _delete_listed(cdp, session, sorted(stored.keys - keys)) and stored.whole
        # Ending a service worker leaves it registered until the deletes, so something could have started it again.
        if (await _look(cdp, domain)).origins or await _workers(cdp, domain, "shared_worker", "service_worker"):
            raise RuntimeError("the site is still open after clearing")
        if await _cookies(cdp, domain):  # last, so a cookie set during that look is caught too
            raise RuntimeError("site cookies remain after clearing")
    return listed
