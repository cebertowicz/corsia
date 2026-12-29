"""The one reader of the agent's browser's page targets, shared by the page resolver and the capture's page watch, and
how the resolver learns which of those pages ran a script."""
from __future__ import annotations

import asyncio
import json
from typing import TYPE_CHECKING
from urllib.parse import urlsplit, urlunsplit
from urllib.request import urlopen

import websockets

from host_access.browser_session_state import BrowserSessionError, CdpCallError

if TYPE_CHECKING:
    from host_access.browser_cdp import CdpClient

PAGES_UNREADABLE = "This page couldn't be checked"
# Chrome's own page that a site clear opens for a moment and reads (browser_stored_sites). It is nobody's tab.
# Not the page that shows the list, /content/all: that one also asks for it itself, and an answer doesn't say to whom.
# Chrome ignores the mark after the question mark. It tells this page from one a person has open.
SETTINGS_PAGE = "chrome://settings/content?corsia"


def is_settings_page(target: dict) -> bool:
    return target.get("url") == SETTINGS_PAGE


def page_targets(endpoint: str, timeout: float = 3) -> list[dict]:
    """Every page target in the agent's browser but SETTINGS_PAGE, read from /json/list on the CDP port ``endpoint`` is on.

    Refused with :data:`PAGES_UNREADABLE` when the list can't be read or isn't a list, so no caller mistakes an
    unreadable browser for one with no pages.
    """
    listing = urlunsplit(("http", urlsplit(endpoint).netloc, "/json/list", "", ""))
    try:
        with urlopen(listing, timeout=timeout) as response:  # nosec B310 - loopback CDP endpoint from agent-browser
            targets = json.load(response)
    except (OSError, ValueError) as exc:
        raise BrowserSessionError(PAGES_UNREADABLE) from exc
    if not isinstance(targets, list):
        raise BrowserSessionError(PAGES_UNREADABLE)
    return [target for target in targets
            if isinstance(target, dict) and target.get("type") == "page" and not is_settings_page(target)]


async def ran_script(tab: CdpClient, name: str, ready: asyncio.Event, listening: list[CdpClient]) -> bool:
    """Whether Chrome reports that ``tab``, not yet connected, ran the script called ``name``, before it answers the one request
    the caller sends next to each of ``listening``.

    ``ready`` is set once Chrome has passed on the request to report, or can't be asked: a page takes requests in the order they
    reach it, so it reports what agent-browser asks of it after that. Chrome's own process says so, by answering the request sent
    next: a stuck page never answers its own. A tab that closes or can't be read ran nothing, as far as this says."""
    try:
        async with tab as cdp:
            await cdp.send("Debugger.setSkipAllPauses", skip=True)  # First: listening must never stop a page at its own breakpoint.
            await cdp.send("Debugger.enable")
            await cdp.call("Target.getTargetInfo")
            last, ran = cdp.next_request(), False
            listening.append(cdp)
            ready.set()
            while (said := json.loads(await cdp.socket.recv())).get("id") != last:
                ran = ran or said.get("method") == "Debugger.scriptParsed" and said["params"].get("url") == name
            return ran
    except (OSError, websockets.WebSocketException, CdpCallError):
        return False
    finally:
        ready.set()
