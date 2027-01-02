"""Hand the login the person submits themselves in the shared browser to the saved-login offer holder.

Only the person's own submit counts: a pane mousePressed, or a pane Enter, read just before it reaches the page.
With a password step open, the step's visible password field and a username beside it are read in an isolated
world and offered (`offer_login`); with none open, a filled-in username is noted (`note_username`), for a sign-in
that asks for the password on its next page. The step's ending then confirms or drops the offer.

What was typed stays in local variables between the read and the holder's call: no log line, exception text,
step, event, global or attribute here ever holds it. Everything kept here is non-secret: which session has an
offer waiting and its site's domain, and which documents an agent may have typed into.

Offer transitions (flight and pending are exclusive: flight is forgotten before pending is set):
    submit -> flight; read failed/timeout -> none after queued drop; read done -> holder call
    offer made -> waiting, refused -> none; probe of a domain neither the field frame's nor the page's -> dropped
    step settles without a field -> confirmed; other step end -> dropped
    new step/session -> old offer dropped in queue order; session end -> dropped or skipped
Confirmed and dropped offers leave capture's pending state; the holder owns confirmed offers.
"""
from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from functools import partial
from typing import Any, Awaitable, Callable, Sequence
from urllib.parse import urlsplit

from host_access import browser_cdp, browser_fill_marks, browser_login_capture_queue as _queue_state, browser_page_watch
from host_access.browser_cdp import CdpClient, PasswordProbe, RunCommand
from host_access.browser_login_capture_cdp import frame_tree as _frame_tree, read_account, read_login
from host_access.browser_login_capture_policy import is_submit, switches_tab, writes_value
from host_access.browser_login_capture_queue import QueueItem as _QueueItem, enqueue as _queue, tasks as _tasks
from host_access.browser_page_watch import ANY_DOCUMENT as _ANY_DOCUMENT, NoWatch, PageWatch
from host_access.browser_domain import registrable_domain
from host_access.browser_steps import password_step
from infra import saved_login_offers

log = logging.getLogger(__name__)
# Measured on PR #3242 (figures in its body); one second bounds a delay that can interrupt a person's thought
# (Nielsen, "Response Times: The 3 Important Limits"). A timeout skips capture; the click still goes through.
CAPTURE_TIMEOUT = 1.0
_WORLD = "corsia-login-capture"
session_key = saved_login_offers.session_key


@dataclass(frozen=True)
class _Pending:
    """An offer waiting on its step's ending: never the login itself."""

    session_key: str
    domain: str
    sites: frozenset[str] = frozenset()  # also the page that embedded the field's frame: the sign-in may land there


@dataclass
class _StepSubmits:
    step: object
    session_key: str
    offered: bool = False
    number: int = 0


@dataclass
class _Flight:
    group: _StepSubmits
    number: int
    session_key: str
    domains: frozenset[str] | None = None  # the field frame's site and the step page's, once read
    verdict: bool | None = None
    probe_domains: set[str] = field(default_factory=set)
    replaced_group: _StepSubmits | None = None


@dataclass
class _ThreadCapture:
    group: _StepSubmits | None = None
    flights: list[_Flight] = field(default_factory=list)
    pending: _Pending | None = None
    marks: dict[str, None] = field(default_factory=dict)
    watches: int = 0  # open rule 7 watches: their marks go to this session's `marks`, so the state stays


_threads: dict[str, _ThreadCapture] = {}


def _state(thread_id: str) -> _ThreadCapture:
    return _threads.setdefault(thread_id, _ThreadCapture())


def _reset_for_tests() -> None:
    _threads.clear()
    _queue_state.reset_for_tests()


def _prune(thread_id: str) -> None:
    state = _threads.get(thread_id)
    if state is not None and not (state.group or state.flights or state.pending or state.marks or state.watches):
        _threads.pop(thread_id, None)


def _mark(thread_id: str, loader: str) -> None:
    _state(thread_id).marks[loader] = None


async def pages_before(runtime: Any, run: RunCommand, args: Sequence[str]) -> frozenset[str] | None:
    """The pages open before an agent command picks its own, for the watch here or the fill marks'; None if neither follows it."""
    if writes_value(args) or browser_fill_marks.runs_script(args):
        return await browser_page_watch.pages_open(runtime, run)
    return None


async def pick_page(runtime: Any, run: RunCommand, args: Sequence[str], *, needed: bool) -> tuple[frozenset[str] | None, str, bool]:
    """pages_before's list, always read first, then the page the command is for ("" when it needs none), and whether
    a script command's page is at the address agent-browser gave (always True for any other command).

    One page target per command: the probe, a read's target and a write all act on the same page.
    """
    before = await pages_before(runtime, run, args)
    if not needed or not browser_fill_marks.runs_script(args):
        return before, await browser_cdp.page_endpoint(run) if needed else "", True
    missed: list[bool] = []
    endpoint = await browser_cdp.page_endpoint(run, lambda: missed.append(True))
    return before, endpoint, not missed


async def agent_writes(thread_id: str, endpoint: str, args: Sequence[str], profile: str | None = None,
                       before: frozenset[str] | None = None) -> PageWatch:
    """Start rule 7's watch before an agent command runs; settle it before the pane gets the page back.

    A command that can't type marks nothing. A batch that types and switches tabs marks every document. ``before``
    is browser_page_watch.pages_open's list.
    """
    if not writes_value(args):
        return NoWatch()
    if switches_tab(args):
        _mark(thread_id, _ANY_DOCUMENT)
        return NoWatch()
    state = _state(thread_id)
    marks, state.watches = state.marks, state.watches + 1  # a late settle can't mark the next session
    writes = PageWatch(marks.setdefault, browser_page_watch.WATCH_TIMEOUT, done=partial(_watch_done, thread_id))
    from host_access import browser_grant_records
    writes.on_url = lambda url: browser_grant_records.observe_session(profile, url)
    try:
        await writes.start(endpoint, before)
    except BaseException:
        await writes.settle()
        raise
    return writes


def _watch_done(thread_id: str) -> None:
    if (state := _threads.get(thread_id)) is not None:
        state.watches -= 1
        _prune(thread_id)


def _marked(thread_id: str, loader: str) -> bool:
    state = _threads.get(thread_id)
    marks = state.marks if state is not None else {}
    return not loader or loader in marks or _ANY_DOCUMENT in marks


async def person_submit(thread_id: str, session_key: str, endpoint: str,
                        open_step: Callable[[], Awaitable[None]] | None = None) -> None:
    """Read before delivering input, then queue holder work without holding the input.

    With no step held, ``open_step`` (the lifecycle's, which imports this module) first lets a shown password
    field open its step, inside the same CAPTURE_TIMEOUT as the read.
    """
    clock = asyncio.get_running_loop().time
    deadline = clock() + CAPTURE_TIMEOUT
    if open_step is not None and password_step(thread_id) is None:
        try:
            async with asyncio.timeout_at(deadline):
                await open_step()
        except Exception as exc:  # the type only: an error's text can quote the page
            log.warning("saved-login capture couldn't check the page before a submit (%s)", type(exc).__name__)
    step = password_step(thread_id)
    item, previous, finished = _queue_state.begin(thread_id, session_key)
    flight = _start_submit(thread_id, session_key, step) if step is not None else None
    read = None
    try:
        read = await asyncio.wait_for(_submit(thread_id, endpoint, step), max(0.0, deadline - clock()))
    except asyncio.CancelledError:
        _queue(thread_id, item, previous, finished, _discard(thread_id, flight), lambda: _skipped(thread_id, flight))
        raise
    except Exception:
        log.warning("saved-login capture skipped a submit it couldn't read")
    if flight is not None:
        if read is None or password_step(thread_id) is not step:
            work = _discard(thread_id, flight)
        else:
            flight.domains = frozenset({_site_domain(read[0]), registrable_domain(step.host)} - {""})
            if any(domain not in flight.domains for domain in flight.probe_domains):
                flight.verdict = False
            work = _offer(thread_id, item, flight, read)
    else:
        work = _note(session_key, read)
    _queue(thread_id, item, previous, finished, work, lambda: _skipped(thread_id, flight))


def _skipped(thread_id: str, flight: _Flight | None) -> None:
    """The submit's session ended before its work ran; a group it replaced still drops its held offer."""
    if flight is not None:
        _drop_replaced(flight)
        _forget(thread_id, flight)


def _start_submit(thread_id: str, session_key: str, step: object) -> _Flight:
    state = _state(thread_id)
    group = state.group
    replaced = None
    if group is None or group.step is not step or group.session_key != session_key:
        replaced = group
        group = _StepSubmits(step, session_key)
        state.group = group
    else:
        for earlier in state.flights:
            if earlier.group is group:
                earlier.verdict = None
    group.number += 1
    flight = _Flight(group, group.number, session_key, replaced_group=replaced)
    state.flights.append(flight)
    state.pending = None
    return flight


async def _submit(thread_id: str, endpoint: str, step):
    async with CdpClient(endpoint) as cdp:  # silent by default: no frame reaches a log
        loader, frames = await _frame_tree(cdp)
        if _marked(thread_id, loader):
            return None
        if step is None:
            return await read_account(cdp, frames, _WORLD, _secure_site)
        return await read_login(cdp, step.nodes, frames, _WORLD, _secure_site)


async def _note(session_key, account) -> None:
    if account is not None:
        try:
            saved_login_offers.note_username(session_key, account[0], account[1])
        except Exception:
            log.warning("saved-login capture couldn't note an account")


async def _discard(thread_id: str, flight: _Flight | None) -> None:
    if flight is not None:
        _drop_replaced(flight)
        if flight.group.offered:
            _settle(flight.session_key, confirm=False)
            flight.group.offered = False
        _forget(thread_id, flight)


def _forget(thread_id: str, flight: _Flight) -> None:
    flights = _state(thread_id).flights
    if flight in flights:
        flights.remove(flight)
    _prune(thread_id)


def _drop_replaced(flight: _Flight) -> None:
    group = flight.replaced_group
    if group is not None and group.offered:
        _settle(group.session_key, confirm=False)
        group.offered = False
    flight.replaced_group = None


async def _offer(thread_id: str, item: _QueueItem, flight: _Flight, login: tuple[str, str, str]) -> None:
    _drop_replaced(flight)
    if flight.verdict is False:
        await _discard(thread_id, flight)
        return
    try:
        made = await asyncio.to_thread(saved_login_offers.offer_login, flight.session_key, login[0], login[1], login[2])
    except Exception:
        log.warning("saved-login capture couldn't hand a submit to the offer holder")
        made = False
    flight.group.offered = made
    _forget(thread_id, flight)
    if not made:
        return
    if item.ended or _state(thread_id).group is not flight.group:
        _settle(item.session_key, confirm=False)
        flight.group.offered = False
        return
    if flight.verdict is False:
        _settle(flight.session_key, confirm=False)
        flight.group.offered = False
        return
    if flight.number != flight.group.number:
        return
    if flight.verdict is not None:
        _settle(flight.session_key, confirm=flight.verdict)
        flight.group.offered = False
    elif password_step(thread_id) is not flight.group.step:
        _settle(flight.session_key, confirm=False)
        flight.group.offered = False
    else:
        _state(thread_id).pending = _Pending(flight.session_key, _site_domain(login[0]), flight.domains or frozenset())


def _secure_site(origin: str) -> bool:
    """Only an https frame's own security origin is a site (rule 3)."""
    return urlsplit(origin).scheme == "https" and bool(urlsplit(origin).hostname)


def _site_domain(site: str) -> str:
    return registrable_domain(urlsplit(site).hostname or "")


def step_decided(thread_id: str, result: PasswordProbe | None, end: str | None, opened: str | None) -> None:
    """Settle a waiting offer from one step event (rules 5 and 6); never raises into the lifecycle.

    A probe of a registrable domain other than the field frame's or the step page's drops it. Otherwise the step's ending confirms it only when the step
    settled, this event's page shows no password field, and no new password step opened; any other ending drops it.
    A person step the agent opens on the next page (a texted code) leaves the offer as an agent's later command would:
    which of the two observes that page first never decides the offer.
    """
    try:
        state = _state(thread_id)
        group = state.group
        flight = next((item for item in reversed(state.flights)
                       if item.group is group and item.number == group.number), None) if group else None
        if flight is not None:
            if result is not None:
                domain = registrable_domain(result.host)
                flight.probe_domains.add(domain)
                if flight.domains is not None and domain not in flight.domains:
                    flight.verdict = False
            if end is not None and flight.verdict is not False:
                flight.verdict = (end == "settle" and result is not None and not result.shown_nodes
                                  and opened != "password")
            return
        if (pending := state.pending) is None:
            return
        if result is not None and registrable_domain(result.host) not in pending.sites | {pending.domain}:
            _resolve(thread_id, confirm=False)
        elif end is not None:
            _resolve(thread_id, confirm=end == "settle" and result is not None and not result.shown_nodes
                     and opened != "password")
    except Exception:
        log.warning("saved-login capture couldn't settle an offer after a browser step event")


def session_ended(thread_id: str, session_key: str | None = None) -> None:
    """The browser session ended: drop any waiting offer and forget the agent's marks.

    The holder's own drop when the browser closes (`browser_control.browser_closed` calling
    `saved_login_offers.drop_thread`) is the safety net; this clears what capture keeps.
    """
    state = _state(thread_id)
    group = state.group
    if session_key is None:
        pending = state.pending
        session_key = (group.session_key if group is not None else
                       _queue_state.latest_session(thread_id) or (pending.session_key if pending is not None else None))
    _queue_state.end_session(thread_id, session_key)
    if group is not None and group.session_key == session_key:
        state.group = None
    if (pending := state.pending) is not None and pending.session_key == session_key:
        _resolve(thread_id, confirm=False)
    state.marks = {}
    _prune(thread_id)


def _resolve(thread_id: str, *, confirm: bool) -> None:
    state = _state(thread_id)
    if (pending := state.pending) is not None:
        state.pending = None
        _settle(pending.session_key, confirm=confirm)
        if (group := state.group) is not None and group.session_key == pending.session_key:
            group.offered = False


def _settle(session_key: str, *, confirm: bool) -> None:
    try:
        if confirm:
            saved_login_offers.confirm_offer(session_key)
        else:
            saved_login_offers.drop_offer(session_key)
    except Exception:
        log.warning("saved-login capture couldn't %s an offer", "confirm" if confirm else "drop")

