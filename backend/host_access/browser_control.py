"""Own page access and password read guards; browser_step_lifecycle owns step transitions."""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from functools import partial
from typing import Awaitable, Callable

from websockets.exceptions import ConnectionClosed

from host_access import browser_cdp_frames, browser_pane_state, browser_saved_fills, browser_step_lifecycle
from host_access.browser_saved_fills import saved_fill_document as _saved_fill_document
from host_access.browser_cdp import PasswordProbe, document_address
from host_access.browser_session_state import BrowserSessionError
from host_access.browser_url import is_http_url as is_http_url, normalize_browser_url as normalize_browser_url
from infra import saved_login_offers, state

log = logging.getLogger(__name__)

PASSWORD_PAGE = (
    "This page asks for a password, so it is the person's to complete. A task for it is in their Needs you "
    "list, and you get a turn once they finish or decline it; end your turn. If they decline, tell them in "
    "chat what you needed the page for and stop."
)
# A tab list on such a page opens no task (browser_step_lifecycle R9), and nor does a failed store write, so
# the person has nothing in Needs you: the refusal promises no task, and asks the person only when the work needs it.
PASSWORD_PAGE_NO_STEP = (
    "This page asks for a password, so it is the person's to complete, and they have no task for it. "
    "Carry on without this browser if your work doesn't need it; only if it does, ask them in chat to sign in "
    "in the shared browser and try again once they reply."
)
# A read guard outlives its step, so its refusal promises nothing about a notice, a task or a turn.
PASSWORD_READ_REFUSED = (
    "This page has shown a password field, so running scripts on it and reading that field stay refused."
)
PAGE_CHECK_FAILED = "This page couldn't be checked"
# The agent's refusal when its own page check fails: every command re-checks the same page, so it names the way out.
# Session teardown passes a failed check (browser_session_commands.guard_close).
PAGE_CHECK_REFUSED = (
    PAGE_CHECK_FAILED + ". If this keeps happening on this page, close the browser with browser_close and open the "
    "page again."
)
# A failed plan write loses at most the person's task for the page, never the browser itself. What became of
# the row is unknown (a failed read or emit leaves it in place), so the wording claims neither state.
STEP_NOT_RECORDED = (
    "Note: the sign-in task for this page may not have been recorded. If you need the person to sign in and "
    "haven't told them, say so in chat."
)
DECLARATION_NOT_RECORDED = (
    "The person step may not have been recorded, so the person may have no task for this page. "
    "Tell them in chat what you need from the page and stop."
)
# A visible password field is the person's to fill in; with no task recorded for it, the command is refused.
PASSWORD_PAGE_UNRECORDED = (
    "This page is waiting for the person to sign in, and their sign-in task couldn't be recorded. "
    "Ask them in chat to sign in in the shared browser, then try again."
)
PERSON_STEP = (
    "This browser step is the person's to complete. A task for it is in their Needs you list, and you get a "
    "turn once they finish or decline it; end your turn. If they decline, tell them in chat what you needed "
    "the page for and stop."
)
# What the person can see right now: the page itself only in an open pane (where the password notice shows), else
# only the task. A hand-off reply states which, so the agent never relies on a page the person can't see.
PANE_OPEN = " The page is open in their browser pane."
NO_PANE = " No browser pane is open, so they see the page only once they open that task."
PASSWORD_DECLINED = (
    "The person declined to enter a password on this page. Tell them in chat what you needed the page for and stop."
)
PERSON_STEP_DECLINED = (
    "The person declined this step on this page, so it can't be given to them again. "
    "Tell them in chat what you needed the page for and stop."
)
FILLED_FIELD_REFUSED = (
    "The person filled in a password field on this page, so until you open another page or reload this one, "
    "only commands that can't show what they typed run here: open, back, forward, reload, click, dblclick, "
    "hover, focus, fill, type, press, select, check, uncheck, scroll, scrollintoview, "
    "wait (but not --fn or --download), tab, snapshot (field values hidden), "
    "get (but not get html, get value or a value attribute), and is. Name each element by its @ref from a "
    "snapshot, not by a CSS selector."
)
FILLED_FIELD_SNAPSHOT_WITHHELD = (
    "Error: this snapshot was withheld. The person filled in a password field on this page, and "
    "agent-browser's output wasn't a snapshot whose field values could be hidden. Run snapshot again."
)
# A saved fill's own lines for the filled page (the server filled the field, not the person), login or item.
SAVED_FILL_REFUSED = (
    "A saved login or saved item was filled on this page, so until you open another page or reload this one, "
    "screenshots are refused here and each element must be named by its @ref from a snapshot, not by a CSS selector. "
    "The rest of this browser session still runs only the commands allowed after a saved fill, on every page."
)
SAVED_FILL_SNAPSHOT_WITHHELD = (
    "Error: this snapshot was withheld. A saved login or saved item was filled on this page, and the browser's "
    "output wasn't a snapshot whose field values could be hidden. Run snapshot again."
)
# Once a password step ends on its own visit (done, declined, or its field hidden), any field on that visit may
# display what the person typed: a text-type field, a show-password toggle, or one that swaps the field for a
# new text input the probe can't tell from any other. So for the rest of the visit only commands that never
# render a field's value or run a page script run, even after the field is gone.
_FILLED_FIELD_COMMANDS = frozenset({
    "open", "back", "forward", "reload", "click", "dblclick", "hover", "focus", "fill", "type", "press",
    "select", "check", "uncheck", "scroll", "scrollintoview", "tab", "is",
    # Sets files on a file field: it renders no field's value and runs no agent script.
    "upload",
    # Only session teardown checks with close (an agent's own close is refused before any page check).
    "close",
})
_FILLED_FIELD_GETS = frozenset({"title", "url", "text", "count", "attr", "box", "styles"})
# wait's options that take one operand and run no script; --fn evaluates one and --download writes a file.
_FILLED_FIELD_WAIT_OPTIONS = frozenset({"--load", "--url", "--text", "--state"})
_FILLED_FIELD_SNAPSHOTS = frozenset({("snapshot",), ("snapshot", "-i")})
# The commands that only list the open tabs; `tab <ref>` switches and `tab new`/`tab close` change them.
_TAB_LISTS = frozenset({("tab",), ("tab", "list")})
# Where each command takes its element. A CSS selector can test a value attribute some frameworks keep in step
# with what was typed (input[value^=a]), so any command's match or failure would answer it; a snapshot ref can't.
_FILLED_FIELD_TARGET_AT = {"click": 1, "dblclick": 1, "hover": 1, "focus": 1, "fill": 1, "type": 1, "select": 1,
                           "check": 1, "uncheck": 1, "scrollintoview": 1, "get": 2, "is": 2, "upload": 1}
_SNAPSHOT_REF = re.compile(r"@e\d+")
# Locates an agent's ref or CSS selector on the page as a backendNodeId, or None when it can't.
Resolve = Callable[[str], Awaitable[int | None]]


@dataclass
class PasswordReadGuard:
    """Only node identities retained for a document; never a plan step or page content."""

    visit: str
    seen_nodes: frozenset[int] = frozenset()


# A document stays read-guarded independently of whether any step is open, and a thread keeps one guard
# per document it has guarded: leaving a tab never lifts it, and a loader id never recurs, so a new
# document is never over-refused. Cleared when the thread's browser closes.
_guarded_visits: dict[str, dict[str, PasswordReadGuard]] = {}


def pane_connected(thread_id: str, connection_token: str, report: Callable[[dict], None] | None = None,
                   probe: browser_pane_state.Probe | None = None, *,
                   session: Callable[[], str | None] | None = None) -> None:
    """Record a shared pane and notify the step owner when it can probe."""
    async def guarded_probe(_known: browser_pane_state.KnownNodes) -> PasswordProbe:
        assert probe is not None
        return await probe(_known_nodes(thread_id))

    browser_pane_state.pane_connected(
        thread_id, connection_token, report, guarded_probe if probe is not None else None,
        on_probe=lambda thread: browser_step_lifecycle.pane_event(thread, "pane_probe_available"), session=session,
        observer=partial(_observe_read_guard, thread_id),
    )


def pane_disconnected(thread_id: str, connection_token: str) -> None:
    """Notify the step owner once no pane remains to probe the page."""
    browser_pane_state.pane_disconnected(
        thread_id, connection_token,
        on_last_probe=lambda thread: browser_step_lifecycle.pane_event(thread, "pane_probe_gone"),
    )


@dataclass(frozen=True)
class PageAccess:
    """What a command the guard let through must carry: its note, whether a snapshot hides field values, and
    whether this is a document a saved login or item was filled in (its lines are then the SAVED_FILL ones)."""

    note: str | None
    filled_field_visit: bool
    saved_fill: bool = False


async def require_page_access(thread_id: str, probe: browser_pane_state.Probe, args: tuple[str, ...], *,
                              resolve: Resolve | None = None, session: str | None = None) -> str | None:
    """Enforce page ownership, then the independent password-visit read guard.

    Returns STEP_NOT_RECORDED when no step is held and the page has no password field but its step couldn't
    be written; the command still runs.
    """
    return (await check_page_access(thread_id, probe, args, resolve=resolve, session=session)).note


async def check_page_access(thread_id: str, probe: browser_pane_state.Probe, args: tuple[str, ...], *,
                            resolve: Resolve | None = None, session: str | None = None,
                            current_session: Callable[[], str | None] | None = None,
                            navigation_url: str | None = None) -> PageAccess:
    """require_page_access, also saying whether a snapshot's field values must be hidden (hide_field_values).

    A command passes with a password field visible only once the person marked it done (R14), or as one of
    browser_open's own commands leaving the page for a different address (R9's navigate): every other path
    with one showing refuses first. Once a password step ended on the visit (finished_visit), only
    _filled_field_allows commands run until the visit ends, with or without a visible field.

    ``navigation_url`` is set only for the commands browser_open builds itself (browser_session_commands.run):
    its get url, its location.href navigation and its load wait. That navigation is checked as `open` is.
    """
    result, note = await _guarded_probe(thread_id, probe, session=session, current_session=current_session,
                                        lists_tabs=tuple(args) in _TAB_LISTS, navigation_url=navigation_url)
    if navigation_url is not None and args[0] == "eval":
        args = ("open", navigation_url)
    if (guarded := _guarded_visits.get(thread_id, {}).get(result.visit)) is not None:
        await _refuse_password_read(guarded, args, resolve)
    saved = _saved_fill_document(thread_id, session, result.visit)
    filled = saved or bool(result.visible_nodes) or browser_step_lifecycle.finished_visit(thread_id, result.visit)
    if filled and not _filled_field_allows(args):
        raise BrowserSessionError(SAVED_FILL_REFUSED if saved else FILLED_FIELD_REFUSED)
    return PageAccess(note, filled, saved)


def _filled_field_allows(args: tuple[str, ...]) -> bool:
    at = _FILLED_FIELD_TARGET_AT.get(args[0])
    if at is not None and len(args) > at and not _SNAPSHOT_REF.fullmatch(args[at]):
        return False
    if args[0] == "snapshot":
        return tuple(args) in _FILLED_FIELD_SNAPSHOTS
    if args[0] == "get":
        if args[1:2] == ("attr",):
            return len(args) == 4 and args[3].strip().casefold() != "value"
        return len(args) >= 2 and args[1] in _FILLED_FIELD_GETS
    if args[0] == "wait":
        position = 1
        while position < len(args):
            if args[position] in _FILLED_FIELD_WAIT_OPTIONS:
                # An operand that looks like an option (wait --text --fn ...) may parse as one.
                if position + 1 >= len(args) or args[position + 1].startswith("-"):
                    return False
                position += 2
            elif args[position].startswith("-") or not (
                    args[position].isdigit() or _SNAPSHOT_REF.fullmatch(args[position])):
                return False
            else:
                position += 1
        return True
    return args[0] in _FILLED_FIELD_COMMANDS


async def reopen_held_page(thread_id: str, probe: browser_pane_state.Probe, reopen: Callable[[], Awaitable[None]]) -> None:
    """After back or forward, load the page again as a new navigation once the session has held a page.

    A page that was in a person step or under the password read guard can come back from the back-forward
    cache, or from its history entry, with its document and filled values. History doesn't say which entry
    that was, so once a session has held any page, every back and forward loads fresh. A failed check
    fails closed: the agent gets no page.
    """
    try:
        result = await probe(_known_nodes(thread_id))
    except Exception as exc:
        raise BrowserSessionError(PAGE_CHECK_REFUSED) from exc
    if result.visible_nodes or _guarded_visits.get(thread_id) or browser_step_lifecycle.held_pages(thread_id):
        await reopen()


async def declare_person_step(thread_id: str, probe: browser_pane_state.Probe, instruction: str, *,
                              session: str | None = None,
                              current_session: Callable[[], str | None] | None = None) -> None:
    """Give the page to the person; an open declaration is a no-op, a decline is final for its visit."""
    instruction = str(instruction).strip()
    if not instruction:
        raise BrowserSessionError("browser person step needs an instruction")
    _, note = await _guarded_probe(thread_id, probe, session=session, instruction=instruction,
                                   current_session=current_session)
    if note is not None:
        raise BrowserSessionError(DECLARATION_NOT_RECORDED)


def leaves_page(address: str, requested: str) -> bool:
    """Whether loading `requested` replaces the page whose probe reported `address` (browser_cdp.document_address).

    A fragment-only change keeps the same document, so it is not leaving. An unknown page address counts as
    the same page, so the command is checked as any other.
    """
    return bool(address) and address != document_address(requested)


async def _guarded_probe(thread_id: str, probe: browser_pane_state.Probe, *, session: str | None = None,
                         instruction: str | None = None,
                         current_session: Callable[[], str | None] | None = None,
                         lists_tabs: bool = False,
                         navigation_url: str | None = None) -> tuple[PasswordProbe, str | None]:
    """Share the agent probe and failure mapping between commands and declarations.

    A step that can't be written is logged and a live step is kept (the next call or re-probe recovers it);
    the page's password guard still applies. A held step refuses every command, close included, as an
    open step does (R7): its task exists, so its normal refusal is true. With no step held, a page showing a
    password field refuses the command, and any other page runs it and the agent gets STEP_NOT_RECORDED.
    """
    try:
        result = await probe(_known_nodes(thread_id))
    except Exception as exc:
        if isinstance(exc, BrowserSessionError) and str(exc) == PAGE_CHECK_FAILED:
            raise BrowserSessionError(PAGE_CHECK_REFUSED) from exc
        log.warning("browser page check failed for thread %s: %s%s", thread_id, type(exc).__name__, _close_codes(exc))
        raise BrowserSessionError(PAGE_CHECK_REFUSED) from exc
    leaving = navigation_url is not None and leaves_page(result.address, navigation_url)
    event = browser_step_lifecycle.Event(
        "declare" if instruction is not None else "list_tabs" if lists_tabs else "navigate" if leaving else "probe",
        result, session=session, instruction=instruction or "",
    )
    try:
        decision = await browser_step_lifecycle.step_event(
            thread_id, event, observer=partial(_observe_read_guard, thread_id),
            page=_page_source(thread_id, probe, current_session))
    except Exception as exc:  # the type only: a chained error's text can quote what the page or CDP returned
        log.warning("browser step for thread %s could not be recorded (%s); a live step is kept for the next call",
                    thread_id, type(exc).__name__)
        _observe_read_guard(thread_id, result, False, False)
        # A held step means its task exists (a failed row read, settle or emit leaves it), so the page is the
        # person's and its normal refusal is true; the kind comes from in-memory state, not the store that failed.
        if browser_step_lifecycle.has_step(thread_id):
            if browser_step_lifecycle.password_page(thread_id):
                raise BrowserSessionError(PASSWORD_PAGE + _ending(thread_id))
            raise BrowserSessionError(PERSON_STEP + seen_by_person(thread_id))
        # With no step held after a failed record, any laid-out password field marks the page as the person's:
        # wider than R9's shown test, so a failed record refuses rather than lets a command through.
        if result.visible_nodes:
            raise BrowserSessionError(PASSWORD_PAGE_NO_STEP if lists_tabs else PASSWORD_PAGE_UNRECORDED)
        return result, STEP_NOT_RECORDED
    messages = {"password": PASSWORD_PAGE + _ending(thread_id), "person": PERSON_STEP + seen_by_person(thread_id),
                "password_declined": PASSWORD_DECLINED, "person_declined": PERSON_STEP_DECLINED,
                "password_no_step": PASSWORD_PAGE_NO_STEP}
    if decision.refusal is not None:
        raise BrowserSessionError(messages[decision.refusal])
    return result, None


def _close_codes(exc: BaseException) -> str:
    """A closed DevTools socket's close codes, numbers only: 1009 is our own size limit, 1006 a lost connection."""
    if not isinstance(exc, ConnectionClosed):
        return ""
    sent, received = exc.sent, exc.rcvd
    return f" (close sent {sent.code if sent else None}, received {received.code if received else None})"


def _page_source(thread_id: str, probe: browser_pane_state.Probe,
                 current_session: Callable[[], str | None] | None) -> browser_pane_state.PageProbe:
    """The agent's probe as a step's own page source, with the guard's known nodes and its observer."""
    async def guarded_probe(_known: browser_pane_state.KnownNodes) -> PasswordProbe:
        return await probe(_known_nodes(thread_id))

    return browser_pane_state.PageProbe(guarded_probe, current_session, partial(_observe_read_guard, thread_id))


def _observe_read_guard(thread_id: str, result: PasswordProbe | None, clear_session: bool, guard_present: bool) -> None:
    """Apply the decided observation before plan effects, keeping all read-guard state local."""
    if clear_session:
        browser_closed(thread_id)
    if result is not None and (result.visible_nodes or guard_present and result.present_nodes):
        _guard(thread_id, result, nodes=result.present_nodes | result.visible_nodes)


def seen_by_person(thread_id: str) -> str:
    """Whether the person can see the page now or only its task."""
    return PANE_OPEN if browser_pane_state.has_pane(thread_id) else NO_PANE


def _ending(thread_id: str) -> str:
    seen = seen_by_person(thread_id)
    if seen == PANE_OPEN:
        return seen + " Post nothing in chat."
    return seen + " If you reply, use one short line pointing them to it in Needs you; don't restate the task or say you made it."


def _guard(thread_id: str, result: PasswordProbe, *, nodes: frozenset[int] | None = None) -> None:
    """Retain password node identities independently of the step lifecycle (AR2)."""
    guards = _guarded_visits.setdefault(thread_id, {})
    guarded = guards.setdefault(result.visit, PasswordReadGuard(result.visit))
    guarded.seen_nodes = guarded.seen_nodes | (result.visible_nodes if nodes is None else nodes)


def _known_nodes(thread_id: str) -> dict[str, frozenset[int]]:
    """Each guarded visit's password node identities, for the probe to match against the live page's visit."""
    return {visit: guarded.seen_nodes for visit, guarded in _guarded_visits.get(thread_id, {}).items()}


def person_input(thread_id: str) -> None:
    """Note input for the lifecycle owner's re-probe cadence."""
    browser_step_lifecycle.person_input(thread_id)


def browser_closed(thread_id: str) -> None:
    """Clear read guards, saved-fill scope, agent presence and any save-login offer; the session hook owns step cleanup."""
    browser_pane_state.agent_left(thread_id)
    _guarded_visits.pop(thread_id, None)
    browser_saved_fills.drop_thread(thread_id)
    saved_login_offers.drop_thread(thread_id)
    from host_access import browser_upload
    browser_upload.drop_thread(thread_id)


async def _refuse_password_read(guarded: PasswordReadGuard, args: tuple[str, ...], resolve: Resolve | None) -> None:
    """Keep a password visit's DOM reads unavailable after its field is hidden (AR2).

    Reached only with no step open (an open step refuses every command first), so the refusal names
    the guard alone, never the person's step.
    """
    if args and args[0] == "eval":
        raise BrowserSessionError(PASSWORD_READ_REFUSED)
    if len(args) >= 3 and args[0] == "get" and args[1] in {"value", "attr"}:
        try:
            node = await resolve(args[2]) if resolve is not None else None
        except Exception as exc:
            log.info("password-visit read target for %s could not be located: %s", guarded.visit, exc)
            node = None
        # A target that can't be located may be the hidden password input itself, so it fails closed. A ref
        # inside a cross-origin frame locates the frame's element, which holds the frame's guarded fields.
        if node is None or node in {browser_cdp_frames.frame_owner(seen) for seen in guarded.seen_nodes}:
            raise BrowserSessionError(PASSWORD_READ_REFUSED)


def password_page(thread_id: str) -> bool:
    """Expose only this thread's password-page boolean to internal consumers."""
    return browser_step_lifecycle.password_page(thread_id)


def announce_browser_opened(thread_id: str) -> None:
    """Tell the thread's pages a successful browser open is now streamable."""
    state.broadcast_to_thread(thread_id, {"type": "browser_opened", "thread_id": thread_id})
