"""A native click on a link that wraps, sent to the link when the middle of its outline is blank."""
from __future__ import annotations

import asyncio
import json
import time
from typing import Any, Sequence

from loguru import logger  # the server drops INFO lines from standard-library loggers
from websockets.exceptions import WebSocketException

from host_access import browser_cli, browser_control, browser_dom_hit, browser_dom_write, browser_tab_script
from host_access.browser_cdp import CdpClient, RunCommand
from host_access.browser_dom_frames import FrameWalk, walk_frames
from host_access.browser_session_state import BrowserSessionError, PageCrashed

_CLICK_ERROR = ("The page gave an error or no answer while handling this click, so it may or may not have gone through. "
                "Take a snapshot to see what the page shows now.")
_MISSED = ("Nothing was clicked. This element's text wraps around a blank middle, and none of its lines could be pressed: "
           "something may cover it, or the page may still be changing. Take a new snapshot and try again, or click "
           "another element.")
_NO_TIME = "Nothing was clicked: the page took too long to answer. Take a snapshot to see what it shows now."
# A click is answered in milliseconds. One that isn't may be held by a box it opened, such as a confirm.
_BOX_CHECK_SECONDS = 1.0


async def click_or_run(owner: Any, runtime: Any, command: RunCommand, endpoint: str, args: Sequence[str], *,
                       lease_id: str | None, timeout: float, document: str | None = "") -> tuple[browser_cli.CommandResult, bool]:
    """Run an agent's command natively, except a script, and a click whose native press would land beside its own link.

    A script runs in ``document`` on the checked tab's own connection (browser_tab_script).

    agent-browser presses the middle of its target's outline and reports the click done, whatever is there. For a
    link that wraps, that can be blank, so this click runs inside the page as it does while a person has the pane open.
    """
    if endpoint and args[0] == "eval" and len(args) == 2:
        return await browser_tab_script.run(owner, runtime, endpoint, args[1], document=document, lease_id=lease_id, timeout=timeout), False
    if endpoint and args[0] == "click" and len(args) == 2:
        started = time.monotonic()
        if clicked := await _click_wrapped(command, endpoint, args, timeout):
            return browser_cli.CommandResult(0, json.dumps({"success": True, "data": clicked}), ""), False
        timeout -= time.monotonic() - started  # the command's one limit covers the look and the click
        if timeout <= 0:
            raise _not_clicked(_NO_TIME)
    return await owner._run_admitted(runtime, args, lease_id=lease_id, timeout=timeout)


async def _click_wrapped(run: RunCommand, endpoint: str, args: Sequence[str], timeout: float) -> dict | None:
    """Click a wrapped link by one of its lines and say so as agent-browser does; None when the native click should run.

    The page calls have no limit of their own, so they share the click's. That time is the only limit on how many
    frames and elements are searched: stopping at a count would refuse a link that is there to click. A page that can't
    be looked at leaves the click to the native path, which reports what is wrong with the page. Once the middle is known
    to be blank, a native press would miss and still be reported as a click, so a link that can't be pressed by a line is
    an error instead.
    """
    blank = pressing = False
    try:
        async with asyncio.timeout(timeout), CdpClient(endpoint) as page:
            box = await browser_dom_hit.read_box(run, args[1])
            if box is None or browser_dom_hit.is_empty(box):
                return None
            blank, walk = await _blank_centre(page, box)
            if not blank:
                return None
            found = await browser_dom_write.locate_target(run, page, args[1], by_line=True, limited=False, walk=walk)
            if found is not None and not found.on_a_line:
                return None  # the page has changed since the look, and the link is at the middle now
            if found is not None:
                pressing = True
                opened_box = await _press(run, found, args)
    except (BrowserSessionError, OSError, TimeoutError, WebSocketException) as exc:
        if pressing:
            _record(f"no result ({type(exc).__name__})")
            # The page function may have pressed before it failed, so the native click must not press again.
            raise BrowserSessionError(_CLICK_ERROR) from exc
        if blank:
            _record(f"not clicked ({type(exc).__name__})")
        if isinstance(exc, PageCrashed):  # the middle may be blank, so the native click could miss and be reported as done
            raise _not_clicked(browser_control.PAGE_CHECK_REFUSED) from exc
        if blank:
            raise _not_clicked(_MISSED) from exc
        logger.info("browser click left to the native click, page not looked at: {}", type(exc).__name__)
        return None
    if found is None:
        _record("not clicked (no line could be pressed)")
        raise _not_clicked(_MISSED)
    _record("opened a box" if opened_box else "clicked")
    return {"clicked": args[1], **({"dialogOpened": True} if opened_box else {})}


def _not_clicked(text: str) -> BrowserSessionError:
    error = BrowserSessionError(text)
    error.may_have_run = False
    return error


def _record(outcome: str) -> None:
    logger.info("browser click on a wrapped link with a blank middle: {}", outcome)


async def _press(run: RunCommand, found: browser_dom_hit.Located, args: Sequence[str]) -> bool:
    """Click the link inside the page; True when the click opened a box, which holds its answer until the box is closed."""
    click = asyncio.create_task(browser_dom_write.write_to(found, args))
    try:
        while not (await asyncio.wait({click}, timeout=_BOX_CHECK_SECONDS))[0]:
            status = browser_cli.json_object((await run(("dialog", "status"), 10)).stdout).get("data")
            if isinstance(status, dict) and status.get("hasDialog") is True:
                return True
        await click
        return False
    finally:
        click.cancel()
        await asyncio.gather(click, return_exceptions=True)


async def _blank_centre(page: CdpClient, box: dict) -> tuple[bool, FrameWalk | None]:
    """Whether the page or a frame holds a wrapped element with this box and a blank middle, and the frames if walked."""
    if await browser_dom_hit.blank_centre_lines(page, box):
        return True, None
    walk = await walk_frames(page, limited=False)
    for frame in walk.frames:
        if await browser_dom_hit.blank_centre_lines(frame.session, box, frame.frame_id):
            return True, walk
    return False, walk
