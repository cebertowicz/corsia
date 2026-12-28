"""Type a saved login into the shared browser's page once the person has approved it (the fill executor).

`fill_saved_login` is server code; an agent reaches it only through browser_fill's saved_login, which names the
login by site and username (tools/browser_saved_login.py). In order: the person's
approval (infra.saved_login_fills), a clean document (browser_fill_marks: no agent script ran in it or on its
site this session, no agent change outlives its documents, and no other window can reach it), where the values go (browser_login_page:
C5, C7), the fill itself, and the sign-in's result (infra.saved_login_results). It holds the session's action
lock throughout, so no agent command runs in the page between the checks and the fill.

This is one of the two modules allowed to read a saved password (tests/test_saved_logins_leaks.py). The value
is read with `may_fill` immediately before it, lives only in `_type`'s locals and the CDP message that types
it, and is never logged, raised, kept, sent in an event or returned. Every text returned is fixed, or is
Governance's approved result text; none carries page data.
"""
from __future__ import annotations

import asyncio
import logging
from functools import partial
from typing import Any
from urllib.parse import urlsplit

from host_access import browser_cdp, browser_control, browser_login_page as page
from host_access import browser_grant_frames, browser_grant_records, browser_saved_fills, browser_session_commands
from host_access import browser_step_lifecycle
from host_access.browser_domain import registrable_domain
from host_access.browser_login_ready import _usable, clean_page
from host_access.browser_session_state import COMMAND_TIMEOUT, BrowserSessionError
from infra import (
    credential_generations, saved_fill_identity, saved_login_fills, saved_login_results, saved_login_scope, saved_logins,
)
from infra.database import write_transaction
from infra.key_store_values import MissingStoredValue
from infra.tool_result_errors import ToolResultText

log = logging.getLogger(__name__)
# How long after submitting the page may take to settle before the result counts as unknown: as long as an agent's
# own browser command may wait on a page. The password step has no limit of its own; the person ends it.
SETTLE_LIMIT = COMMAND_TIMEOUT
ASKED = ("The person has been asked to approve filling the saved login for {site} ({username}). Nothing was "
         "filled; try again once they approve it.")
NO_BROWSER = "No browser is open for this thread, so nothing was filled. Open the sign-in page first."
NOT_CLEAN = ("The saved login for {site} wasn't filled: an agent's script or browser change, or another open window, "
             "could reach the sign-in page.")
UNKNOWN = ("The saved login for {site} ({username}) was filled and sent, but the page didn't show whether the sign-in "
           "worked. Take a snapshot to see where the page is.")
# Every other status's line; each is formatted with the login's site and username. A failed call's first line shows in
# the chat, so a username goes on the second.
REFUSED = {
    "no_field": ("The saved login for {site} wasn't filled: this page doesn't show exactly one password field.\n"
                 "If it asks for the username first, enter {username}, go on to the password page and try again."),
    "http_frame": "The saved login wasn't filled: the password field isn't on a secure (https) page.",
    "hidden_frame": ("The saved login for {site} wasn't filled: its sign-in form is in a part of the page that isn't "
                     "showing. Ask the person to open the sign-in so it shows on the page, then try again."),
    "frame_origin": "The saved login for {site} wasn't filled: the password field belongs to another site.",
    "form_action": "The saved login for {site} wasn't filled: the sign-in form sends to another site.",
    "insecure_action": "The saved login for {site} wasn't filled: the sign-in form doesn't send securely (https).",
    "get_form": "The saved login for {site} wasn't filled: the sign-in form would put the password in the page address.",
    "changed": "The saved login for {site} wasn't filled: the sign-in form changed while it was being checked.",
    "no_grant": "The saved login for {site} wasn't filled: the person's approval ended before it could be used.",
    "missing": ("The saved login for {site} wasn't filled: its saved password is missing. "
                "Ask the person to save it again in Settings › Credentials."),
    "gone": "The saved login wasn't filled: it's no longer saved.",
    "page": ("The saved login for {site} wasn't filled: the page didn't respond as expected. Take a snapshot to see "
             "where it is."),
    "uncertain": ("The saved login for {site} may have been typed into the page, and its form may have been sent: the "
                  "page didn't respond as expected.\nUsername: {username}. Take a snapshot to see where the page is."),
    "unsubmitted": ("The saved login for {site} was filled, but its form couldn't be sent. Take a snapshot and "
                    "use the page's sign-in button."),
}
# Statuses whose line leads the person's own sign-in step.
_PERSON_SIGNS_IN = {"not_clean": NOT_CLEAN, "get_form": REFUSED["get_form"]}
# What opens the text when the person declined the sign-in; the step's own text follows on the second line.
REJECTED_DECLINED = "The saved login for {site} didn't work, so it's now marked out of date.\nUsername: {username}."
OUT_OF_DATE_DECLINED = "The saved login for {site} is out of date.\nUsername: {username}."
# The login was out of date when asked for, then updated or deleted before the sign-in could be given.
CHANGED_SINCE = ("The saved login for {site} was out of date when you asked, and has changed since.\n"
                 "Username: {username}. Try again.")
# The ends after which the sign-in's result is known and recorded by its own result function.
_RESULT_KNOWN = frozenset({"signed_in", "rejected"})


#: The longest time an agent may ask for, in whole minutes: the grant cap. A standing grant is the person's choice
#: alone, so nothing an agent passes can ask for one.
MAX_MINUTES = saved_login_fills.MAX_GRANT_SECONDS // 60


def refused(text: str) -> ToolResultText:
    """A fill's text that reads failed. A failed call's first line shows in the chat, so it names no username and lists
    no usernames or items; those go on the second line."""
    return ToolResultText(text, failed=True)


def login_named(thread_id: str, site: str, username: str) -> str | None:
    """The id of the login this thread may use for this site and username, or None. Never shown to the agent."""
    return next((login.id for login in _usable(thread_id, site) if login.username == username), None)


def usable_usernames(thread_id: str, page_url: str) -> list[str]:
    """The usernames this thread may use on the page's site; the page chooses the list and nothing else."""
    return [login.username for login in _usable(thread_id, page_url)]


def _owner() -> Any:
    from host_access.processes import PROCESS_OWNER
    return PROCESS_OWNER.browser_sessions()


async def fill_saved_login(thread_id: str, login_id: str, *, requested_seconds: int | None = None) -> str:
    """Fill a saved login into the thread's shared page and return the agent's result text.

    ``requested_seconds`` is only the duration a new request asks for; a live grant is used as it is.
    """
    if not await asyncio.to_thread(saved_login_scope.may_fill, thread_id, login_id):
        return await _ask(thread_id, login_id, requested_seconds)
    try:
        login = await asyncio.to_thread(saved_logins.get_login, login_id)
    except ValueError:
        return refused(REFUSED["gone"])
    owner = _owner()
    try:
        await owner._pin_native()
        runtime = await owner._admit(thread_id, lease_id=None, show_window=None, session="existing")
    except BrowserSessionError:
        return refused(NO_BROWSER)
    async with runtime.action_lock:
        if browser_grant_records.fenced(runtime.record.site_profile):
            return refused(NO_BROWSER)  # A site clear fences agent commands on browsers holding its site.
        try:
            status = await _fill(thread_id, login, runtime, partial(browser_session_commands._command, owner, runtime, None))
        except Exception as exc:  # noqa: BLE001 - any failure is the fixed page line; nothing typed escapes in it
            log.warning("saved-login fill stopped: %s", type(exc).__name__)
            status = "page"
    return await _result(owner, thread_id, login, status)


async def _ask(thread_id: str, login_id: str, requested_seconds: int | None) -> str:
    """No live approval: ask the person for one, or give them the sign-in when the login is out of date."""
    try:
        await asyncio.to_thread(
            partial(saved_login_fills.request_fill, thread_id, login_id, requested_seconds=requested_seconds))
    except (saved_login_fills.FillApprovalNotTheirs, saved_fill_identity.FillLoginOwnSite) as refusal:
        # Nothing about another person's login, or a sign-in to CORSIA itself, reaches this person as a sign-in step.
        return refused(str(refusal))
    except saved_login_fills.FillApprovalError as refusal:
        text = declined = no_step = str(refusal)
        # By its type, never by the login read below, which may have changed since: only this refusal names the username.
        if isinstance(refusal, saved_fill_identity.FillLoginOutOfDate):
            declined = OUT_OF_DATE_DECLINED.format(site=refusal.site, username=refusal.username)
            no_step = CHANGED_SINCE.format(site=refusal.site, username=refusal.username)
        try:
            login = await asyncio.to_thread(saved_logins.get_login, login_id)
        except ValueError:
            return refused(no_step)
        if login.status != saved_logins.STATUS_OUT_OF_DATE:
            return refused(no_step)
        return await _person_step(_owner(), thread_id, login, text, declined)
    try:
        login = await asyncio.to_thread(saved_logins.get_login, login_id)
    except ValueError:
        return refused(REFUSED["gone"])
    return ASKED.format(site=login.site, username=login.username)


async def _fill(thread_id: str, login: saved_logins.SavedLogin, runtime: Any, command: Any) -> str:
    """Fill a clean document; any agent mark on it, its site or the session, or a linked window, is 'not_clean'.

    The page is never reloaded: a site or session mark outlives a reload, so it can't make the page clean, and
    it would lose the person's progress on it.
    """
    session, site = runtime.record.session, saved_logins.normalized_site(login.site)
    domain = registrable_domain(urlsplit(site).hostname or "")
    # Everything up to the submit (reading the page, checking it, typing, sending) shares one COMMAND_TIMEOUT: the
    # fill holds the browser's command lock, so a page that stops answering must not hold every other command.
    deadline = asyncio.get_running_loop().time() + COMMAND_TIMEOUT
    async with asyncio.timeout_at(deadline):
        endpoint = await browser_cdp.page_endpoint(command)
        browser = await browser_cdp.browser_endpoint(command, page.PAGE_CHECK_FAILED)
    async with browser_cdp.CdpClient(endpoint) as cdp:
        async with asyncio.timeout_at(deadline):
            tree = await cdp.call("Page.getFrameTree")
            loader = browser_cdp.loader_id(tree)
            # Before the first check that can refuse: a fill tried on this visit is never ready again, whatever it ends as.
            browser_saved_fills.mark_tried_fill(thread_id, session, loader)
            clean = await clean_page(thread_id, session, loader, domain, browser, endpoint)
        if not clean:
            return "not_clean"
        # A sign-in in a frame can land the tab on the page that embedded it: its site is a sign-in's own too.
        page_site = registrable_domain(browser_cdp.main_host(tree))
        return await _fill_on(cdp, thread_id, login, session, endpoint, loader, domain, deadline, page_site,
                              runtime.record.site_profile)


async def _fill_on(cdp: browser_cdp.CdpClient, thread_id: str, login: saved_logins.SavedLogin, session: str | None,
                   endpoint: str, loader: str, domain: str, deadline: float, page_site: str = "",
                   profile: str | None = None) -> str:
    """Each step up to the submit ends by `deadline`; a timeout counts as the failure of the step it stopped.

    `page_site` is the page's registrable domain at the fill: a sign-in may land there as well as on `domain`.
    `profile` is where the site is recorded for its clear."""
    async with asyncio.timeout_at(deadline):
        form = await page.find_form(cdp, saved_logins.normalized_site(login.site), saved_logins.normalized_site)
        if isinstance(form, str):
            return form
        if browser_cdp.loader_id(await cdp.call("Page.getFrameTree")) != loader:
            return "changed"
        await _record_sign_in(profile, domain, form)
    requests = page.Requests(domain, loader)
    try:
        async with asyncio.timeout_at(deadline):
            await requests.start(endpoint)
        status = await _type(cdp, form, thread_id, login, deadline, session, loader)
        if status in {"no_grant", "missing"}:
            return status
        try:
            # From here the value may be in the page, so every end records a result exactly once, and a failure
            # is never reported as nothing filled: 'uncertain' until the submit answers, then 'unknown' until
            # the page settles.
            if status == "typed":
                status = "uncertain"
                requests.submitted(asyncio.get_running_loop().time())
                async with asyncio.timeout_at(deadline):
                    sent = await page.submit(cdp, form)
                if sent in {"enter", "clicked"}:
                    status = "unknown"
                    status = await _settled(endpoint, domain, requests, frozenset({page_site} - {""}))
                else:
                    status = "unsubmitted"
            return status
        except Exception as exc:  # noqa: BLE001 - reduced to its type; the result is the status reached so far
            log.warning("saved-login fill stopped after typing began: %s", type(exc).__name__)
            return status
        finally:
            if status not in _RESULT_KNOWN:
                await _record_unknown(thread_id, login)
    finally:
        await requests.stop()


async def _record_sign_in(profile: str | None, domain: str, form: page.SignInForm) -> None:
    """Before a site is signed in, note it if it isn't recorded; in a frame, record the frame's storage key too.

    The key lets the site's clear find the frame's data. Of a site not recorded yet, as under an approval that lasts
    until revoked, no key is written. The top page needs none: its saved data is found by the site's own address. A
    failure here never stops the fill.
    """
    if profile is None:
        return
    await asyncio.to_thread(browser_grant_records.signing_in, profile, domain)
    if form.top or form.session is None or form.frame_id is None:
        return
    try:
        key = (await form.session.call("Storage.getStorageKeyForFrame", frameId=form.frame_id)).get("storageKey")
        if browser_grant_frames.key_domain(key) != domain:
            raise ValueError("storage key of another site")
        await asyncio.to_thread(browser_grant_records.observe_frames, profile, [key])
    except Exception as exc:  # noqa: BLE001 - reduced to its type; the clear then says its record is partial
        log.warning("could not record the sign-in frame for %s (%s)", domain, type(exc).__name__)
        await asyncio.to_thread(browser_grant_records.frame_missed, profile, domain)


async def _record_unknown(thread_id: str, login: saved_logins.SavedLogin) -> None:
    try:
        await asyncio.to_thread(saved_login_results.fill_unknown, thread_id, login.id)
    except Exception as exc:  # noqa: BLE001 - a failed audit write must not replace the fill's own result
        log.warning("saved-login fill result couldn't be recorded: %s", type(exc).__name__)


async def _type(cdp: browser_cdp.CdpClient, form: page.SignInForm, thread_id: str, login: saved_logins.SavedLogin,
                deadline: float, session: str | None, loader: str) -> str:
    """'no_grant' or 'missing' when nothing was read, so nothing was typed; else type_values's status, or 'uncertain'."""
    try:
        text = await asyncio.to_thread(_saved_value, thread_id, login.id)
    except MissingValue:
        return "missing"
    if text is None:
        return "no_grant"
    # Before anything is typed: this document under the filled-field allowlist, and the session under the
    # saved-sign-in command limit. An unread loader id counts as every document.
    browser_saved_fills.mark_saved_fill(thread_id, session, loader)
    try:
        async with asyncio.timeout_at(deadline):
            return await page.type_values(cdp, form, login.username, text)
    except Exception as exc:  # noqa: BLE001 - the error is reduced to its type; the value never leaves here
        log.warning("saved-login fill couldn't type: %s", type(exc).__name__)
        return "uncertain"
    finally:
        del text


class MissingValue(Exception):
    """A live grant's saved value is missing."""


class GrantEnded(Exception):
    """Authorization changed while a value was read."""


def _saved_value(thread_id: str, login_id: str) -> str | None:
    """The saved value, only under a live approval checked immediately before it is read."""
    try:
        with write_transaction(None, scope='saved_login_fill_read') as db:
            if not saved_login_scope.may_fill(thread_id, login_id, db=db):
                return None
            before = credential_generations.read_snapshot(db, 'login', login_id, thread_id)
        try:
            value = saved_logins.password_for_fill(login_id)
        finally:
            with write_transaction(None, scope='saved_login_fill_read') as db:
                if (not saved_login_scope.may_fill(thread_id, login_id, db=db) or
                        credential_generations.read_snapshot(db, 'login', login_id, thread_id) != before):
                    raise GrantEnded
        return value
    except MissingStoredValue:
        raise MissingValue from None
    except (GrantEnded, ValueError):
        return None


async def _settled(endpoint: str, site_domain: str, requests: page.Requests,
                   sites: frozenset[str] = frozenset()) -> str:
    """Wait for the page to settle as the password step does: 'signed_in', 'rejected', or 'unknown'.

    The page must settle on the saved site's registrable domain or another of `sites` (the page that embedded a
    sign-in frame); anywhere else the result is 'unknown'.

    It re-probes REPROBE_AFTER_INPUT after the submit and after each change, and settles once the page's
    document, host and shown password field have held for REPROBE_EVERY with no sign-in request started
    since the submit still open (one the fill page sent stops counting once the page has moved on from it and its
    response has arrived). One still open at SETTLE_LIMIT, however slow, leaves the result 'unknown': a slow server
    is never read as a rejected password. Each probe ends by the same limit, so a page that stops answering ends
    the wait there too.
    """
    clock = asyncio.get_running_loop().time
    deadline, last, still_since = clock() + SETTLE_LIMIT, None, clock()
    while clock() < deadline:
        await asyncio.sleep(browser_step_lifecycle.REPROBE_AFTER_INPUT)
        try:
            # A CdpClient logs no frame, so a typed value a page keeps in an attribute never reaches a log.
            async with asyncio.timeout(deadline - clock()):
                probe = await browser_cdp.page_password_probe(endpoint, {})
        except Exception:  # noqa: BLE001 - a page mid-navigation can't be probed; the next probe decides
            last = None
            continue
        now, state = clock(), (probe.visit, probe.host, bool(probe.shown_nodes))
        if state != last or requests.open_since_submit(probe.visit):
            last, still_since = state, now
            continue
        if now - still_since < browser_step_lifecycle.REPROBE_EVERY:
            continue
        if registrable_domain(probe.host) not in sites | {site_domain}:
            return "unknown"
        if not probe.shown_nodes:
            return "signed_in"
        if requests.seen:
            return "rejected"
    return "unknown"


async def _result(owner: Any, thread_id: str, login: saved_logins.SavedLogin, status: str) -> str:
    """The agent's text for a status; exactly one result function after a typed fill that settled."""
    if status == "signed_in":
        return await asyncio.to_thread(saved_login_results.fill_succeeded, thread_id, login.id)
    if status == "rejected":
        text = await asyncio.to_thread(saved_login_results.fill_failed, thread_id, login.id)
        declined = REJECTED_DECLINED.format(site=login.site, username=login.username)
        return await _person_step(owner, thread_id, login, text, declined)
    if status in _PERSON_SIGNS_IN:
        text = _PERSON_SIGNS_IN[status].format(site=login.site)
        return await _person_step(owner, thread_id, login, text, text)
    if status == "unknown":
        return UNKNOWN.format(site=login.site, username=login.username)
    return refused(REFUSED[status].format(site=login.site, username=login.username))


async def _person_step(owner: Any, thread_id: str, login: saved_logins.SavedLogin, given: str, declined: str) -> str:
    """Give the sign-in to the person: `given` with the step's text once they have it. A step they declined is refused(),
    opening with `declined`, and one that couldn't be recorded is DECLARATION_NOT_RECORDED."""
    try:
        await owner.declare_person_step(thread_id, f"Sign in to {urlsplit(login.site).netloc} yourself.")
    except BrowserSessionError as exc:
        text = str(exc)
        if text in {browser_control.PERSON_STEP_DECLINED, browser_control.PASSWORD_DECLINED}:
            return refused(f"{declined} {text}")
        # A step already open on this page (a password page or a person step) is the person's sign-in.
        if not text.startswith((browser_control.PASSWORD_PAGE, browser_control.PERSON_STEP)):
            return refused(browser_control.DECLARATION_NOT_RECORDED)
    except Exception as exc:  # noqa: BLE001 - an unrecorded step is reported to the agent as such
        log.warning("saved-login person step couldn't be declared: %s", type(exc).__name__)
        return refused(browser_control.DECLARATION_NOT_RECORDED)
    return f"{given} {browser_control.PERSON_STEP}{browser_control.seen_by_person(thread_id)}"
