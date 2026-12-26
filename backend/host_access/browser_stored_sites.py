"""Read from Chrome's own settings page where it holds saved data of one site.

No CDP call lists what is stored. This page does: each address with saved data and, for data saved inside another site's
page, the site of that page. ``browser_site_clear`` opens it, reads it here and closes it before its deletes.

The page is Chrome's own and can change with any version, so every part of the answer is checked, and one that doesn't
read as expected is ``Unreadable``. Chrome names no site around what was saved inside a page that isn't http or https: such
an entry is left out, and the rest is used. test_browser_stored_sites_real pins the page on real Chrome.
"""
from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from host_access import browser_cdp
from host_access.browser_domain import registrable_domain, url_domain
from host_access.browser_session_state import CdpCallError

log = logging.getLogger(__name__)

# Chrome loads its record of saved databases (IndexedDB) when something first uses one after it starts, and until then its
# list leaves them all out. The page asking for its own databases, of which it has none, is such a use.
_LOAD_DATABASES = "indexedDB.databases().then(() => null)"
# The cut to the site's own domain happens in the page, so the other sites' names stay there.
_LIST = """(async () => {
  const cr = await import('chrome://resources/js/cr.js');
  const listed = new Promise(done => cr.addWebUiListener('onStorageListFetched', done));
  await cr.sendWithPromise('getAllSites');
  const own = host => host === DOMAIN || host.endsWith('.' + DOMAIN), found = [];
  for (const group of await listed) for (const one of group.origins)
    if (own(new URL(one.origin).hostname.replace(/^\\[|\\]$|\\.$/g, '')))  // as registrable_domain names a host
      found.push({origin: one.origin, framed: one.isPartitioned, around: group.etldPlus1});
  return found })()"""


class Unreadable(RuntimeError):
    """Chrome's page didn't answer as expected."""


@dataclass(frozen=True)
class Stored:
    origins: frozenset[str]  # saved in the site's own pages
    keys: frozenset[str]  # the storage keys of what its frames saved inside other pages
    whole: bool  # no entry was left out, and Chrome had loaded its record of databases before it made the list


async def _run(cdp: Any, session: str, expression: str) -> object:
    answer = await cdp.call_in(session, "Runtime.evaluate", expression=expression, awaitPromise=True, returnByValue=True)
    if "exceptionDetails" in answer:
        raise Unreadable("the page's script failed")  # never its text, which can name a site
    return answer.get("result", {}).get("value")


def _keys(origin: str, around: str) -> set[str]:
    """The storage keys a frame of ``origin`` can have inside a page of the site ``around``, named without its scheme."""
    scheme, host = urlsplit(origin).scheme, urlsplit(origin).hostname or ""
    # Inside a page of its own site, with another site's frame between, the key has a form of its own.
    return {f"{origin}/^31" if (outer, around) == (scheme, registrable_domain(host)) else f"{origin}/^0{outer}://{around}"
            for outer in ("http", "https")}


async def read(cdp: Any, session: str, domain: str) -> Stored:
    """What Chrome lists for the domain, read in the settings page ``session`` is on. Each step has one browser call's time."""
    # The list comes from Chrome, not from the page's own scripts, so it needs the page open but not finished loading.
    async with asyncio.timeout(browser_cdp.BROWSER_CALL_TIMEOUT):
        while await _run(cdp, session, "location.protocol") != "chrome:":
            await asyncio.sleep(0.02)
    origins, keys, whole = set(), set(), True
    try:
        async with asyncio.timeout(browser_cdp.BROWSER_CALL_TIMEOUT):
            await _run(cdp, session, _LOAD_DATABASES)
    except (CdpCallError, TimeoutError, Unreadable) as exc:
        log.warning("Chrome's record of saved databases could not be loaded (%s)", type(exc).__name__)
        whole = False  # the list may lack them, but not what else is saved
    async with asyncio.timeout(browser_cdp.BROWSER_CALL_TIMEOUT):
        rows = await _run(cdp, session, _LIST.replace("DOMAIN", json.dumps(domain)))
    if not isinstance(rows, list):
        raise Unreadable("not a list")
    for row in rows:
        origin, framed, around = (row.get(name) for name in ("origin", "framed", "around")) if isinstance(row, dict) else (None,) * 3
        if not isinstance(origin, str) or not isinstance(framed, bool) or not isinstance(around, str | None) or around == "":
            raise Unreadable("an entry has another shape")
        if url_domain(origin) != domain:
            continue  # the page cuts by name alone; a host under a public suffix is another site
        origin = origin.rstrip("/")
        if not framed:
            origins.add(origin)
        elif around:
            keys |= _keys(origin, around)
        else:
            whole = False
    return Stored(frozenset(origins), frozenset(keys), whole)
