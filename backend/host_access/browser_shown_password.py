"""Remember, in memory only, the page visits on which a check saw a password field the person could see.

browser_control holds such a visit to the commands allowed after a finished password step. The notes are kept apart
from the step answers (browser_step_lifecycle): any answer there makes every later back and forward load afresh.
A new document always has a new visit id, so a note never reaches another page or another browser.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
from dataclasses import dataclass, field

from host_access import browser_cdp_frames, browser_pane_state
from host_access.browser_cdp import PAGE_PROBE_MAX_MESSAGE, CdpClient, PasswordProbe, loader_id

log = logging.getLogger(__name__)
_visits: dict[str, set[str]] = {}


@dataclass
class _Check:
    """The paced looks at one tab while the person types there. A tab that never answers holds up no other tab's."""

    typed: bool = False  # since the last look began
    pasted: asyncio.Event = field(default_factory=asyncio.Event)  # the same, for a paste: the next look waits for no rest
    over: asyncio.Event | None = None  # set once the look under way has ended; None between looks
    task: asyncio.Task[None] | None = None


# Each thread's checks by the tab they ask, None when its pane can't say which.
_checks: dict[str, dict[str | None, _Check]] = {}


def note(thread_id: str, result: PasswordProbe | None) -> None:
    """Note the visit when this check saw a shown password field."""
    if result is not None and result.shown_nodes:
        _visits.setdefault(thread_id, set()).add(result.visit)


def noted(thread_id: str, visit: str) -> bool:
    return visit in _visits.get(thread_id, ())


def forget(thread_id: str) -> None:
    """The thread's browser closed."""
    _visits.pop(thread_id, None)
    for check in _checks.pop(thread_id, {}).values():
        if check.task is not None:
            check.task.cancel()


def person_typed(thread_id: str, *, pace: float, pasting: bool = False) -> None:
    """Look at the page now, or once the pace allows it; this opens no step and holds no input.

    Called before and after each key press or paste: the first look starts before the page has the input, and one
    more always follows the last input. ``pace``: the seconds between the end of one look and the start of the next.
    ``pasting``: a paste is about to reach the page. It can fill in a whole password at once, so its look waits for no pace.
    """
    if not (sources := browser_pane_state.pane_probes(thread_id)):
        return
    target = sources[0].page() if sources[0].page is not None else None
    checks = _checks.setdefault(thread_id, {})
    if (check := checks.get(target)) is not None:
        check.typed = True
        if pasting:
            check.pasted.set()
        return
    checks[target] = check = _Check()
    check.task = asyncio.create_task(_run(thread_id, target, check, pace))


async def _run(thread_id: str, target: str | None, check: _Check, pace: float) -> None:
    """Look, rest, and look again for as long as the person typed since the last look began: a key pressed during a look gets another."""
    try:
        while True:
            check.typed = False
            check.pasted.clear()
            try:
                await _look(thread_id, target, check)
            except Exception as exc:  # the type only: an error's text can quote the page
                log.info("page check while the person typed failed (%s)", type(exc).__name__)
            with contextlib.suppress(TimeoutError):  # Not wait_for: on Python 3.11 it can swallow a stop.
                async with asyncio.timeout(pace):
                    await check.pasted.wait()
            if not check.typed:
                return
    finally:  # here, not in a callback: a key pressed after the last rest must start a new check
        checks = _checks.get(thread_id, {})
        if checks.get(target) is check:
            del checks[target]
            if not checks:
                del _checks[thread_id]


async def _look(thread_id: str, target: str | None, check: _Check) -> None:
    check.over = asyncio.Event()
    try:
        if target is not None and _visits.get(thread_id) and noted(thread_id, await _visit(target)):
            return
        if not (sources := browser_pane_state.pane_probes(thread_id)):
            return
        source = sources[0]
        if target is not None and source.page is not None and source.page() != target:
            return  # The pane shows another tab now, and its probe would ask that one.
        note(thread_id, await source.probe({}))
    finally:
        check.over.set()
        check.over = None


async def _visit(target: str) -> str:
    """Which document the tab shows: one question, in place of a whole page check."""
    async with CdpClient(target, max_size=PAGE_PROBE_MAX_MESSAGE) as cdp:
        await browser_cdp_frames.hear_crash(cdp)
        return loader_id(await cdp.call("Page.getFrameTree"))


async def answered(thread_id: str, target: str) -> bool:
    """Wait for a look under way on this tab to answer or fail, and say whether there was one: it may have seen a field
    that is gone now, and the page may have changed meanwhile.

    A look at another tab says nothing about this one, and that tab may never answer.
    """
    checks = _checks.get(thread_id, {})
    under_way = [check.over for tab in (None, target) if (check := checks.get(tab)) is not None and check.over is not None]
    for over in under_way:
        await over.wait()
    return bool(under_way)
