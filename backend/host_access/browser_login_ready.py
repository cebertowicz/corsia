"""Whether an approved saved login may sign this thread in right now, and the page checks a fill makes of it.

The guard asks (browser_control's page check, through browser_step_lifecycle) whether the agent's one usable
saved login would fill on the page it refuses; the fill executors (browser_login_fill, browser_item_fill) run
the same checks when the fill itself happens. This module imports neither browser_control,
browser_step_lifecycle nor browser_session_commands, so the guard can reach it while the action lock is held.
It reads no password: it answers only a login's site and username.
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any
from urllib.parse import urlsplit

from host_access import browser_cdp, browser_fill_marks, browser_grant_records, browser_login_page as page
from host_access import browser_saved_fills
from host_access.browser_domain import registrable_domain
from host_access.browser_session_state import COMMAND_TIMEOUT
from infra import saved_login_fills, saved_login_results, saved_login_scope, saved_logins

log = logging.getLogger(__name__)


def saved_site(url: str) -> str | None:
    """The https origin a login would be saved under, or None for anything else: the site an agent names to use it."""
    try:
        parts = urlsplit(url.strip())
        return saved_logins.normalized_site(f"{parts.scheme}://{parts.netloc}")
    except ValueError:
        return None


def _usable(thread_id: str, url: str) -> list[saved_logins.SavedLogin]:
    """The logins saved for this URL's https origin by the person who owns the thread (C3: the server's thread row).

    In this version an agent may use every login its person saved; each fill still needs their grant. A login
    someone else saved is left out, so it answers exactly as one that doesn't exist.
    """
    origin = saved_site(url)
    if origin is None:
        return []
    try:
        user_id = saved_login_fills.thread_record(thread_id)[0]
        return [login for login in saved_logins.logins_for_site(origin) if login.saved_by == user_id]
    except ValueError:
        return []


async def clean_page(thread_id: str, session: str | None, loader: str, domain: str, browser: str,
                     endpoint: str) -> bool:
    """No agent change in the session, no agent script in this document or on the saved site, no linked window.
    The saved-item fill (browser_item_fill) runs this same check."""
    if (browser_fill_marks.session_marked(thread_id, session) or browser_fill_marks.scripted(thread_id, loader)
            or browser_fill_marks.site_marked(thread_id, session, domain)):
        return False
    async with browser_cdp.CdpClient(browser) as cdp:
        return not await page.linked_windows(cdp, endpoint.rstrip("/").rsplit("/", 1)[-1])


async def ready_login(thread_id: str, runtime: Any, command: Any, endpoint: str, visit: str) -> tuple[str, str] | None:
    """The one saved login this thread may fill on this page right now — its site and username — or None.

    Ready means every check the fill itself would make passes now: an approval that may fill, one login saved
    by this thread's person for the password field's own site over https, an unfenced profile, a clean document
    and the form the fill accepts. One check is the lookup's own: a field that declares it takes a new
    password is never ready. A fill already tried on this visit is never ready again. Any exception is
    None — the page keeps its own decision — and only the exception's type name is logged.
    """
    try:
        return await _ready(thread_id, runtime, command, endpoint, visit)
    except Exception as exc:  # noqa: BLE001 - a lookup that cannot answer leaves the page's own decision
        log.info("saved-login readiness for thread %s unresolved: %s", thread_id, type(exc).__name__)
        return None


async def _ready(thread_id: str, runtime: Any, command: Any, endpoint: str, visit: str) -> tuple[str, str] | None:
    """The checks in the fill's own order, under the fill's own COMMAND_TIMEOUT; a failed one answers None."""
    session = runtime.record.session
    if (browser_saved_fills.tried_fill(thread_id, session, visit)
            or browser_grant_records.fenced(runtime.record.site_profile)):
        return None
    deadline = asyncio.get_running_loop().time() + COMMAND_TIMEOUT
    async with asyncio.timeout_at(deadline):
        async with browser_cdp.CdpClient(endpoint) as cdp:
            listed = await page.listing_origin(cdp)
            if listed is None:
                return None
            if listed == page.PAGE_ADDRESS:
                info: Any = (await cdp.call("Target.getTargetInfo")).get("targetInfo")
                listed = info.get("url") if isinstance(info, dict) else None
            if not isinstance(listed, str):
                return None
            site = saved_site(listed)
            if site is None:
                return None
            logins = await asyncio.to_thread(_usable, thread_id, listed)
            if len(logins) != 1:
                return None
            login = logins[0]
            # A fill this thread already tried in this browser session — whatever it ended as — is never
            # ready again on a new document of the same page: an unconfirmed submit must not repeat.
            if (browser_saved_fills.saved_fill_session(thread_id, session)
                    and await asyncio.to_thread(saved_login_results.fill_attempted, thread_id, login.id)):
                return None
            if not await asyncio.to_thread(saved_login_scope.may_fill, thread_id, login.id):
                return None
            tree = await cdp.call("Page.getFrameTree")
            browser = await browser_cdp.browser_endpoint(command, page.PAGE_CHECK_FAILED)
            domain = registrable_domain(urlsplit(site).hostname or "")
            if not await clean_page(thread_id, session, browser_cdp.loader_id(tree), domain, browser, endpoint):
                return None
        # Chrome reports a page's frames once per connection, and listing_origin used that one: the form is read on its own.
        async with browser_cdp.CdpClient(endpoint) as cdp:
            form = await page.find_form(cdp, saved_logins.normalized_site(site), saved_logins.normalized_site)
        # A field that asks for a new password is a sign-up or a password change, so the page stays the person's.
        return (login.site, login.username) if not isinstance(form, str) and not form.new_password else None
