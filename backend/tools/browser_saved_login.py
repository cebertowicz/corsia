"""browser_fill's saved paths: an agent names a saved login by site and username, or a saved item by its name and
the field it goes in, and the server fills it.

The agent never sees a password, an item's value, its length or a login id. Which logins it may use, and the
fill itself, are the fill executors' (host_access.browser_login_fill, host_access.browser_item_fill), read on the
server from the calling thread. Here are only the argument checks, which never clamp, the site whose usernames a
no-match lists (the origin of the frame holding the page's sign-in field, else the page's address), and the names
and labels of the items it may ask for.
"""

from __future__ import annotations

import asyncio
from typing import Any, TypeGuard
from urllib.parse import urlsplit

from websockets.exceptions import WebSocketException

from host_access import browser_cdp, browser_item_fill, browser_login_fill, browser_login_page, browser_login_ready
from host_access.browser_session_state import BrowserSessionError
import infra.saved_items as saved_items  # mypy resolves a new submodule only this way

EXCLUSIVE = "Error: saved_login fills a saved login on its own; leave out selector and text."
ITEM_EXCLUSIVE = "Error: saved_item needs selector (the field) and no text or saved_login."
NO_ITEM = "No saved item has that name. Saved items you may ask for: {items}."
NO_ITEMS = "No saved item has that name, and there are no saved items you may ask for."
BAD_LOGIN = "Error: saved_login needs a site (its https address) and a username."
BAD_MINUTES = f"Error: minutes is a whole number from 1 to {browser_login_fill.MAX_MINUTES}."
NO_MATCH = "No saved login you may use matches that site and username."
ON_PAGE = " Saved logins you may use on this page, with site {site}: {usernames}."
NONE_ON_PAGE = " You may use no saved login on this page, with site {site}."
NO_PAGE = (" No saved logins are listed, because no https sign-in page could be read in the browser. Open the site's "
           "sign-in page and try again; this refusal then names the site to use.")
NO_ONE_SITE = (" No saved logins are listed, because this sign-in page has no one https site to list them by: it or "
               "the frame holding its sign-in fields isn't https, or those fields are split across more than one "
               "frame. Trying again on this page lists nothing more.")
# _page_url's answer when the page was read but its sign-in fields name no one https site to list by.
READ_NO_SITE = ""


def _good_minutes(minutes: object) -> TypeGuard[int | None]:
    return minutes is None or (isinstance(minutes, int) and not isinstance(minutes, bool)
                               and 1 <= minutes <= browser_login_fill.MAX_MINUTES)


async def fill_item(thread_id: str, saved_item: object, selector: str, minutes: object) -> str:
    """The agent's result text for a saved item: a refusal of its arguments, an unknown name with the names and
    labels it may ask for (never a value), or the item fill executor's own text."""
    if not _good_minutes(minutes):
        return BAD_MINUTES
    items = await asyncio.to_thread(saved_items.list_items)
    if not isinstance(saved_item, str) or saved_item not in {item.name for item in items}:
        listed = ", ".join(f'{item.name} ("{item.label}")' for item in items)
        # A list of names isn't refused(): a failed call's first line shows in the chat.
        return NO_ITEM.format(items=listed) if listed else browser_login_fill.refused(NO_ITEMS)
    requested = None if minutes is None else minutes * 60
    return await browser_item_fill.fill_saved_item(thread_id, saved_item, selector, requested_seconds=requested)


async def fill(thread_id: str, saved_login: object, minutes: object) -> str:
    """The agent's result text: a refusal of its arguments, a no-match, or the fill executor's own text."""
    if not _good_minutes(minutes):
        return BAD_MINUTES
    named = _named(saved_login)
    if named is None:
        return BAD_LOGIN
    login_id = await asyncio.to_thread(browser_login_fill.login_named, thread_id, *named)
    if login_id is None:
        return await _no_match(thread_id)
    requested = None if minutes is None else minutes * 60
    return await browser_login_fill.fill_saved_login(thread_id, login_id, requested_seconds=requested)


def _named(saved_login: object) -> tuple[str, str] | None:
    if not isinstance(saved_login, dict):
        return None
    site, username = saved_login.get("site"), saved_login.get("username")
    if not isinstance(site, str) or not site or not isinstance(username, str) or not username:
        return None
    return site, username


async def _no_match(thread_id: str) -> str:
    """The list names the site it was chosen by, as a login is matched: a sign-in field in a frame from another
    site lists that frame's logins, and only naming that site reaches them (#3937)."""
    url = await _page_url(thread_id)
    site = browser_login_ready.saved_site(url) if url else None
    if site is None:
        # A read page with no one https site (fields split across more than one frame, or not https) gives the same
        # answer again; with no browser, a failed read or no web page open, opening the sign-in page can name the site.
        read_no_site = url == READ_NO_SITE or url is not None and urlsplit(url).scheme == "http"
        return browser_login_fill.refused(NO_MATCH + (NO_ONE_SITE if read_no_site else NO_PAGE))
    usernames = await asyncio.to_thread(browser_login_fill.usable_usernames, thread_id, site)
    if usernames:  # a list isn't refused(): a failed call's first line shows in the chat
        return NO_MATCH + ON_PAGE.format(site=site, usernames=", ".join(usernames))
    return browser_login_fill.refused(NO_MATCH + NONE_ON_PAGE.format(site=site))


async def _page_url(thread_id: str) -> str | None:
    """The address whose saved logins a no-match lists, without opening a browser that isn't open: the origin of the
    frame holding the page's sign-in field (browser_login_page.listing_origin), else the page's own address.

    Read from the page target, not through an agent command: an agent command on a page showing a password field
    would open the person's sign-in step and be refused, and this read only chooses which usernames to list.
    """
    from host_access.processes import PROCESS_OWNER, ProcessOwnerError

    owner = PROCESS_OWNER.browser_sessions()
    if not await owner.has_session(thread_id):
        return None
    try:
        async with browser_cdp.CdpClient(await owner.page_endpoint(thread_id)) as cdp:
            async with asyncio.timeout(browser_cdp.BROWSER_CALL_TIMEOUT):
                listed = await browser_login_page.listing_origin(cdp)
                if listed is None:
                    return READ_NO_SITE
                if listed != browser_login_page.PAGE_ADDRESS:
                    return listed
                info: Any = (await cdp.call("Target.getTargetInfo")).get("targetInfo")
    except (BrowserSessionError, ProcessOwnerError, OSError, WebSocketException, TimeoutError):
        # The page closed or its browser went away mid-read: the list is left out, as with no browser.
        return None
    url = info.get("url") if isinstance(info, dict) else None
    return url if isinstance(url, str) else None
