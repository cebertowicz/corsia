"""Remember, in memory only, the page visits on which a check saw a password field the person could see.

browser_control holds such a visit to the commands allowed after a finished password step. The notes are kept apart
from the step answers (browser_step_lifecycle): any answer there makes every later back and forward load afresh.
A new document always has a new visit id, so a note never reaches another page or another browser.
"""
from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field

from host_access import browser_pane_state
from host_access.browser_cdp import CdpClient, PasswordProbe, loader_id

log = logging.getLogger(__name__)
_visits: dict[str, set[str]] = {}
# Each thread's paced looks while the person types, and the threads typed in since their last look began.
_checks: dict[str, asyncio.Task[None]] = {}
_typed: set[str] = set()


@dataclass
class _Look:
    """A page check under way: the tab it asks (None when its pane can't say), and whether it has ended."""

    target: str | None
    over: asyncio.Event = field(default_factory=asyncio.Event)


_looks: dict[str, _Look] = {}


def note(thread_id: str, result: PasswordProbe | None) -> None:
    """Note the visit when this check saw a shown password field."""
    if result is not None and result.shown_nodes:
        _visits.setdefault(thread_id, set()).add(result.visit)


def noted(thread_id: str, visit: str) -> bool:
    return visit in _visits.get(thread_id, ())


def forget(thread_id: str) -> None:
    """The thread's browser closed."""
    _visits.pop(thread_id, None)
    _typed.discard(thread_id)
    if (check := _checks.pop(thread_id, None)) is not None:
        check.cancel()


def person_typed(thread_id: str, *, pace: float) -> None:
    """Look at the page now, or once the pace allows it; this opens no step and holds no input.

    Called before and after each key press or paste: the first look starts before the page has the input, and one
    more always follows the last input. ``pace``: the seconds between the end of one look and the start of the next.
    """
    if thread_id in _checks:
        _typed.add(thread_id)
    else:
        _checks[thread_id] = asyncio.create_task(_check(thread_id, pace))


async def _check(thread_id: str, pace: float) -> None:
    """Look, rest, and look again for as long as the person typed since the last look began: a key pressed during a look gets another."""
    try:
        while True:
            try:
                await _look(thread_id)
            except Exception as exc:  # the type only: an error's text can quote the page
                log.info("page check while the person typed failed (%s)", type(exc).__name__)
            await asyncio.sleep(pace)
            if thread_id not in _typed:
                return
            _typed.discard(thread_id)
    finally:  # here, not in a callback: a key pressed after the last rest must start a new check
        if _checks.get(thread_id) is asyncio.current_task():
            del _checks[thread_id]


async def _look(thread_id: str) -> None:
    if not (sources := browser_pane_state.pane_probes(thread_id)):
        return
    target = await sources[0].page() if sources[0].page is not None else None
    if target is not None and _visits.get(thread_id) and noted(thread_id, await _visit(target)):
        return
    look = _looks[thread_id] = _Look(target)
    try:
        note(thread_id, await sources[0].probe({}))
    finally:
        look.over.set()
        if _looks.get(thread_id) is look:
            del _looks[thread_id]


async def _visit(target: str) -> str:
    """Which document the tab shows: one question, in place of a whole page check."""
    async with CdpClient(target) as cdp:
        return loader_id(await cdp.call("Page.getFrameTree"))


async def answered(thread_id: str, target: str) -> None:
    """Wait for a look under way on this tab to answer or fail; it may have seen a field that is gone now.

    A look at another tab says nothing about this one, and that tab may never answer.
    """
    if (look := _looks.get(thread_id)) is not None and look.target in {None, target}:
        await look.over.wait()
