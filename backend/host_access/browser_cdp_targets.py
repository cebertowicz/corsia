"""The one reader of the agent's browser's page targets, shared by the page resolver and the capture's page watch, and
what tells one of those pages from another at the same address."""
from __future__ import annotations

import json
from urllib.parse import urlsplit, urlunsplit
from urllib.request import urlopen

from host_access.browser_session_state import BrowserSessionError

PAGES_UNREADABLE = "This page couldn't be checked"
# Tells one page from another: its site, which a page can't change, and when its document started, or its address where
# the page has put something else in performance's place. Never shown to anyone.
WHICH_DOCUMENT = "location.origin + ' ' + (window.performance?.timeOrigin ?? location.href)"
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
