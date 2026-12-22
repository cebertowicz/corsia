"""Clear one site's browser data using the origins CDP can identify.

The site's own pages close. Its frames inside other sites' pages go blank, and those pages stay open.
Closed origins are cleared when they were recorded or have a matching cookie.
"""
from __future__ import annotations

import asyncio
from typing import Awaitable, Callable, TypeVar
from urllib.parse import urlsplit

from host_access import browser_cdp, browser_site_frames
from host_access.browser_domain import registrable_domain, url_domain
from host_access.browser_session_state import CdpCallError

# Chrome for Testing 152.0.7977.75, disposable profile: Storage.setCookies filled
# 25 domains x 180 cookies with 4,000-byte values. Chrome kept 3,296 plain cookies
# (its global limit), yielding a ~13.96 MB getCookies reply (~4,237 bytes/cookie).
# With 25 partitions added, 3,346 cookies (50 partitioned) yielded ~14.18 MB.
# 32 MiB covers the full plain jar plus roughly 4,000 full-size partitioned cookies.
SITE_CLEAR_MAX_MESSAGE = 32 * 1024 * 1024
# What each round does with a site's frame in another site's page. A page can put its frame back before the round's
# deletes, so the site is looked for again after them: blanked once more, then its page closes.
_ROUNDS = ("blank", "blank", "close the page")


T = TypeVar("T")


async def _call(cdp, method, *, session=None, **params):
    return await asyncio.wait_for(cdp.call_in(session, method, **params), browser_cdp.BROWSER_CALL_TIMEOUT)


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


class _Clear:
    """One clear on one connection: what it has found of the site, and the page it works through."""

    def __init__(self, cdp: browser_cdp.CdpClient, domain: str, origins: set[str]) -> None:
        self.cdp, self.domain, self.origins = cdp, domain, origins
        self.storage_keys: set[str] = set()
        self.session = ""  # a page that stays open; Network and Storage commands need a page session

    async def call(self, method: str, *, session: str | None = None, **params: object) -> dict:
        return await _call(self.cdp, method, session=session, **params)

    async def cookies(self) -> list:
        """The site's cookies; every host that holds one is a host whose saved data is deleted."""
        cookies = (await self.call("Storage.getCookies")).get("cookies")
        if not isinstance(cookies, list):
            raise RuntimeError("cookie read did not return a list")
        matched = [cookie for cookie in cookies if cookie_matches(cookie, self.domain)]
        hosts = {self.domain, *(cookie["domain"].lstrip(".").rstrip(".").lower() for cookie in matched)}
        self.origins.update(f"{scheme}://{host}" for host in hosts for scheme in ("http", "https"))
        return matched

    async def targets(self) -> list[dict]:
        targets = (await self.call("Target.getTargets")).get("targetInfos")
        if not isinstance(targets, list):
            raise RuntimeError("target read did not return a list")
        rows = [row for row in targets if isinstance(row, dict) and row.get("type") in ("page", "iframe")]
        if not all(isinstance(row.get("targetId"), str) for row in rows):
            raise RuntimeError("page has no target id")
        return rows

    async def _read(self, reader: Callable[[dict], Awaitable[T]], target: dict, left: list[str]) -> T | None:
        """Read one target; None when it went away meanwhile, which `left` then names. One that is still there and
        can't be read raises."""
        try:
            return await reader(target)
        except (CdpCallError, asyncio.TimeoutError):
            if any(row["targetId"] == target["targetId"] for row in await self.targets()):
                raise
            left.append(target["targetId"])
            return None

    async def _page(self, target: dict) -> tuple[str, set[str]]:
        """A page's session, and the site's origins in its own process."""
        session = (await self.call("Target.attachToTarget", targetId=target["targetId"], flatten=True)).get("sessionId")
        if not isinstance(session, str):
            raise RuntimeError("page attachment failed")
        seen = _frames((await self.call("Page.getFrameTree", session=session)).get("frameTree"), self.domain)
        url = target.get("url")
        if not browser_site_frames.names_a_site(url):  # a page the site opened at about:blank is still the site's
            key = await browser_site_frames.storage_key(self.call, session, target["targetId"])
            url = url if key is None else browser_site_frames.key_origin(key)
        if origin := _origin(url, self.domain):
            seen.add(origin)
        return session, seen

    async def _frame(self, target: dict) -> browser_site_frames.SiteFrame | None:
        return await browser_site_frames.read(self.call, target, lambda url: _origin(url, self.domain))

    async def sweep(self, action: str) -> bool:
        """Take the site off every page: close its own pages and blank its frames. False when none was there.

        A page or frame that went away while it was read may have been the site's, and may have saved data since the
        last delete, so it counts as there.
        """
        targets = await self.targets()
        left: list[str] = []
        contexts = (await self.call("Target.getBrowserContexts")).get("browserContextIds")
        if not isinstance(contexts, list):
            raise RuntimeError("browser contexts could not be read")
        closing: list[str] = []
        staying: dict[str, str] = {}
        default: list[str] = []  # getBrowserContexts lists only created contexts; other pages use the default one
        for target in targets:
            if target["type"] != "page" or (page := await self._read(self._page, target, left)) is None:
                continue
            session, seen = page
            self.origins.update(seen)
            if seen:
                closing.append(target["targetId"])
                continue
            staying[target["targetId"]] = session
            if target.get("browserContextId") not in contexts:
                default.append(target["targetId"])
        frames = [frame for target in targets if target["type"] == "iframe"
                  and (frame := await self._read(self._frame, target, left)) is not None]
        # Read before any frame goes blank: a blank frame no longer says where its data was kept.
        self.storage_keys.update(frame.storage_key for frame in frames if frame.storage_key)
        self.origins.update(frame.origin for frame in frames if frame.origin)
        # A frame whose page is closing goes with it. One whose page went away meanwhile is looked for next round.
        around = {frame.target: page_id for frame in frames
                  if (page_id := browser_site_frames.page_of(frame.target, targets)) in staying}
        kept = {frame.target: frame for frame in frames if frame.target in around}
        stuck = set(kept)
        if action == "blank" and kept:
            stuck = await browser_site_frames.blank(
                self.cdp, kept, {target: staying[page_id] for target, page_id in around.items()})
        closing.extend(sorted({around[target] for target in stuck}))
        await self._close(closing, [staying[page_id] for page_id in default if page_id not in closing])
        return bool(closing or frames or left)

    async def _close(self, closing: list[str], open_sessions: list[str]) -> None:
        # Network.deleteCookies and Storage.clearDataForOrigin need a page session, and closing Chrome's last tab
        # would end it, so the clear works through a page that stays open. It makes a page only when none does,
        # and leaves that page open as the browser's tab: a page opened and closed again within the clear can
        # close under a client still attaching to it, and Chrome then drops that client's pending reply, so the
        # agent's daemon waits on it for good (#3776).
        if open_sessions:
            self.session = open_sessions[0]
        else:
            target_id = (await self.call("Target.createTarget", url="about:blank")).get("targetId")
            if not isinstance(target_id, str):
                raise RuntimeError("clear target could not be created")
            session = (await self.call("Target.attachToTarget", targetId=target_id, flatten=True)).get("sessionId")
            if not isinstance(session, str):
                raise RuntimeError("clear target could not be attached")
            self.session = session
        for target_id in closing:
            result = await self.call("Target.closeTarget", targetId=target_id)
            if result.get("success") is not True:
                raise RuntimeError("target close was not confirmed")
        # Chrome confirms a close before the page is gone, and a page still there could save its data again after
        # the deletes, so they wait until it has left Chrome's list.
        async def gone() -> None:
            while any(row["targetId"] in closing for row in await self.targets()):
                await asyncio.sleep(0.02)
        await asyncio.wait_for(gone(), browser_cdp.BROWSER_CALL_TIMEOUT)

    async def delete(self) -> bool:
        """Delete the site's cookies and saved data. False when a cookie is there again right after."""
        cookies = await self.cookies()
        await self.call("Network.enable", session=self.session)
        for cookie in cookies:
            params = {key: cookie[key] for key in ("name", "domain", "path", "partitionKey") if key in cookie}
            if not all(key in params for key in ("name", "domain", "path")):
                raise RuntimeError("cookie identity incomplete")
            await self.call("Network.deleteCookies", session=self.session, **params)
        for origin in sorted(self.origins):
            await self.call("Storage.clearDataForOrigin", session=self.session, origin=origin, storageTypes="all")
        for key in sorted(self.storage_keys):
            await self.call("Storage.clearDataForStorageKey", session=self.session, storageKey=key, storageTypes="all")
        return not await self.cookies()


async def clear(endpoint: str, site: str, *, recorded_origins: tuple[str, ...] = ()) -> None:
    """Take the site off every page, delete its cookies and saved data, and look again until none of it is there.

    Returning means: every delete succeeded, the cookie re-read after the last one was empty, and no page or frame
    of the site was open after it. An unrelated response can still set a cookie after that re-read.
    """
    domain = url_domain(site)
    if not domain:
        raise ValueError("site has no registrable domain")
    origins = {origin for value in (site, *recorded_origins) if (origin := _origin(value, domain))}
    async with browser_cdp.CdpClient(endpoint, max_size=SITE_CLEAR_MAX_MESSAGE) as cdp:
        state = _Clear(cdp, domain, origins)
        await state.cookies()  # before any page closes, which could take a host's last cookie with it
        cookies_gone = False
        for action in _ROUNDS:
            if not await state.sweep(action) and cookies_gone:
                break
            cookies_gone = await state.delete()
        else:
            if not cookies_gone:
                raise RuntimeError("site cookies remain after clearing")
            if await state.sweep("close the page"):
                raise RuntimeError("the site is still open after clearing")
