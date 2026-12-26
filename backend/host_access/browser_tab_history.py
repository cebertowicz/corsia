"""The history of the tabs that stay open when a site is cleared: which of them showed the site, and forgetting it.

``browser_site_clear`` closes the pages that show the site. A tab that showed it earlier stays open on its present page,
and ``forget`` makes it forget where it has been, so Back and Forward do nothing there until it visits new pages. Chrome
can't forget one site only.

Chrome lists the addresses a tab's own page had, never those of its frames, so ``FrameWatch`` notes in ``TabNotes``
which tabs showed a recorded site anywhere in them. The notes are in memory only, for recorded sites only.
"""
from __future__ import annotations

from collections.abc import Awaitable, Callable

from host_access import browser_cdp
from host_access.browser_session_state import CdpCallError
from host_access.browser_site_clear import _attach, _call, _origin, _targets, _went_away

Tabs = Callable[[], Awaitable[frozenset[str] | None]]  # the tabs known to have shown the site; None: any may have


class TabNotes:
    """For each open tab, by its target id, the recorded sites it has shown in its own page or in a frame."""

    def __init__(self) -> None:
        self._sites: dict[str, set[str]] = {}  # "" for a tab that isn't known

    def shown(self, tab: str | None, domain: str) -> None:
        self._sites.setdefault(tab or "", set()).add(domain)

    def closed(self, tab: str | None) -> None:
        if tab:
            self._sites.pop(tab, None)

    def keep(self, domains: frozenset[str]) -> None:
        """Drop the sites that are no longer recorded."""
        self._sites = {tab: kept for tab, sites in self._sites.items() if (kept := sites & domains)}

    def clear(self) -> None:
        self._sites.clear()

    def of(self, domain: str) -> frozenset[str] | None:
        """The tabs that showed the site, or None when one that isn't known did."""
        tabs = frozenset(tab for tab, sites in self._sites.items() if domain in sites)
        return None if "" in tabs else tabs


async def forget(cdp: browser_cdp.CdpClient, domain: str, tabs: Tabs | None) -> None:
    """Make each open tab that showed the site forget its history; with no ``tabs`` to ask, every open tab.

    A tab that closes meanwhile is done. One that gives no answer, or that Chrome refuses, fails the clear.
    """
    noted = await tabs() if tabs is not None else None
    for tab in await _targets(cdp, ("page",)):
        try:
            session = await _attach(cdp, tab)
            entries = (await _call(cdp, "Page.getNavigationHistory", session=session)).get("entries")
            if not isinstance(entries, list) or not all(isinstance(entry, dict) for entry in entries):
                raise RuntimeError("tab history could not be read")
            showed = noted is None or tab in noted or any(_origin(entry.get("url"), domain) for entry in entries)
            if showed and len(entries) > 1:  # with one entry there is nowhere to go back to
                await _call(cdp, "Page.resetNavigationHistory", session=session)
        except (CdpCallError, TimeoutError) as exc:
            if not await _went_away(cdp, tab, exc):
                raise
