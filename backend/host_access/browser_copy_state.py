"""Read a running browser's sign-in for a copy, without opening a tab or loading a page in it; and write a
closed copy's new sign-ins back into it (``write_back``).

The result has agent-browser's state-file shape (``{"cookies": [...], "origins": [...]}``), which the copy
restores with ``state load``. Cookies come from the whole browser; page storage only from the tabs already
open, read in place. agent-browser's own ``state save`` instead loads each origin the session visited in a
new tab of the holder's browser, and can stall there for its whole timeout.

Each tab's storage is read through the DevTools storage domain under the origin the browser reports for
that tab, never by running script in the page, so a page can't choose which site's storage it fills.
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any
from urllib.parse import urlsplit

from host_access import browser_cdp
from host_access.browser_session_state import BrowserSessionError

log = logging.getLogger(__name__)
# A live tab answers a storage read in milliseconds; a stuck one (a busy script, an open dialog) never does.
# 2 s is far above a live answer on a loaded machine, so only a stuck tab is left out.
_PAGE_TIMEOUT = 2.0
# Tabs are read one after another and share this budget, so the whole read (two browser-wide calls of
# browser_cdp.BROWSER_CALL_TIMEOUT, then this) ends inside the copy's own limit
# (browser_session_launch._COPY_READ_TIMEOUT, 30 s) and the cookies already read are always kept.
_PAGES_BUDGET = 12.0


# On a cookie a closing copy keeps: the value the copy started with (None if it had none). Not a CookieParam.
SEEDED = "corsiaSeededValue"


def replacing_nothing_newer(kept: list[dict], live: Any) -> list[dict]:
    """Kept cookies that overwrite nothing the browser changed after the copy started (#2860).

    A cookie the browser now holds with a value other than the copy's starting one is a sign-in made there
    since; it is the later one, so it stays and the copy's is dropped.
    """
    def _key(cookie: dict) -> tuple:
        return cookie.get("name"), cookie.get("domain"), cookie.get("path")
    now = {_key(cookie): cookie.get("value") for cookie in live or () if isinstance(cookie, dict)}
    return [cookie for cookie in kept
            if _key(cookie) not in now or now[_key(cookie)] in (cookie.get(SEEDED), cookie.get("value"))]


async def write_back(endpoint: str, kept: list[dict], fields: tuple[str, ...]) -> None:
    """Write kept cookies the browser hasn't since changed into it, as CookieParams of ``fields``.

    Storage.setCookies never navigates a page. The read and the write share the one bound the write had alone.
    """
    async def _write(cdp: browser_cdp.CdpClient) -> None:
        live = (await cdp.call("Storage.getCookies")).get("cookies")
        if params := [{key: cookie[key] for key in fields if key in cookie
                       and not (key == "expires" and cookie.get("session"))}
                      for cookie in replacing_nothing_newer(kept, live)]:
            await cdp.call("Storage.setCookies", cookies=params)
    async with browser_cdp.CdpClient(endpoint, max_size=None) as cdp:
        await asyncio.wait_for(_write(cdp), browser_cdp.BROWSER_CALL_TIMEOUT)


async def read(endpoint: str) -> dict[str, list[dict[str, Any]]]:
    """The browser's cookies, and the storage of each open web page; a page that doesn't answer is left out."""
    async with browser_cdp.CdpClient(endpoint, max_size=None) as cdp:
        cookies = (await asyncio.wait_for(
            cdp.call("Storage.getCookies"), browser_cdp.BROWSER_CALL_TIMEOUT)).get("cookies")
        targets = (await asyncio.wait_for(
            cdp.call("Target.getTargets"), browser_cdp.BROWSER_CALL_TIMEOUT)).get("targetInfos")
        pages = [(str(target.get("targetId")), origin) for target in targets or ()
                 if (origin := _page_origin(target)) is not None]
        origins: dict[str, dict[str, Any]] = {}
        deadline = asyncio.get_running_loop().time() + _PAGES_BUDGET
        for index, (target_id, origin) in enumerate(pages):
            remaining = deadline - asyncio.get_running_loop().time()
            if remaining <= 0:
                log.info("browser sign-in copy left out the storage of %d open pages: out of time", len(pages) - index)
                break
            try:
                # A late answer to a stuck page carries an older request id, which later reads here skip.
                storage = await asyncio.wait_for(_page_storage(cdp, target_id, origin), min(_PAGE_TIMEOUT, remaining))
            except (TimeoutError, BrowserSessionError) as exc:
                log.info("browser sign-in copy left out one page's storage: %s", type(exc).__name__)
                continue
            if storage is not None:
                origins[origin] = storage
    return {"cookies": [cookie for cookie in cookies or () if isinstance(cookie, dict)],
            "origins": list(origins.values())}


def _page_origin(target: object) -> str | None:
    """The web origin the browser reports for a page target; None for anything else."""
    if not isinstance(target, dict) or target.get("type") != "page":
        return None
    parts = urlsplit(str(target.get("url", "")))
    host = parts.netloc.rpartition("@")[2]
    if parts.scheme not in ("http", "https") or not host:
        return None
    return f"{parts.scheme}://{host}"


async def _page_storage(cdp: browser_cdp.CdpClient, target_id: str, origin: str) -> dict[str, Any] | None:
    session = (await cdp.call("Target.attachToTarget", targetId=target_id, flatten=True)).get("sessionId")
    if not isinstance(session, str):
        return None
    # Closing this connection detaches the session; a detach here could itself wait on a stuck page.
    local = await _items(cdp, session, origin, local=True)
    per_tab = await _items(cdp, session, origin, local=False)
    if not local and not per_tab:
        return None
    return {"origin": origin, "localStorage": local, "sessionStorage": per_tab}


async def _items(cdp: browser_cdp.CdpClient, session: str, origin: str, *, local: bool) -> list[dict[str, str]]:
    result = await cdp.call_in(session, "DOMStorage.getDOMStorageItems",
                               storageId={"securityOrigin": origin, "isLocalStorage": local})
    return [{"name": entry[0], "value": entry[1]} for entry in result.get("entries") or ()
            if isinstance(entry, list) and len(entry) == 2 and all(isinstance(part, str) for part in entry)]
