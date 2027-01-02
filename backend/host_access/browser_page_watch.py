"""A page watch: mark every document an agent command passes through.

Two callers depend on it: login capture's rule 7 (browser_login_capture, a command that can type) and the
saved-login fill's marks (browser_fill_marks, a command that can run script). A change here changes both.

A second CDP connection to the agent's page sees each main-frame Page.frameNavigated while the command runs,
back/forward cache restores included, and a restored document keeps its loader id (checked on Chrome for
Testing 152). So the start document, each document the page shows and the end document are all marked,
whatever loads the command caused. A click can also open a new page, and agent-browser runs the rest of the
command there (checked on Chrome for Testing 152), out of this watch's sight: so a page that appears while the
command runs marks every document of the session, as does a failure anywhere, cancel included. A page can also
open once the command has picked its own and before the watch starts, so the caller lists the pages before the
pick (pages_open) and a page that isn't on that list, nor the picked one, counts the same.
"""
from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable
from typing import Any

from loguru import logger

from host_access.browser_cdp import CdpClient, RunCommand, browser_endpoint
from host_access.browser_cdp_targets import PAGES_UNREADABLE, page_targets

# How long a watch may take to start, and to settle after its command; both callers use it. A watch opened in about
# 2 ms and settled in 1-5 ms on Chrome for Testing 152 (PR #3242); a script command's watch makes the same calls.
# Waiting holds the agent's command, then the pane; expiring marks every document, so capture makes no offer and
# the fill refuses the session, and the person's own sign-in still goes through. Five seconds is three orders above.
WATCH_TIMEOUT = 5.0
# Stands for "a document whose loader couldn't be read": the thread's every document counts as marked.
ANY_DOCUMENT = ""


def _loader(frame: object) -> str:
    loader = frame.get("loaderId") if isinstance(frame, dict) else None
    return loader if isinstance(loader, str) and loader else ANY_DOCUMENT


def _page_ids(endpoint: str, timeout: float) -> frozenset[str]:
    """Every page target's id in the agent's browser; an unreadable list raises, and the watch marks every document."""
    return frozenset(str(target.get("id")) for target in page_targets(endpoint, timeout))


async def pages_open(runtime: Any, run: RunCommand) -> frozenset[str]:
    """The pages open now, read before a command picks its page, for PageWatch.start.

    A list that can't be read is empty: every page but the picked one then counts as opened since. So is the list
    of a browser that isn't known to have started. A browser that can't be asked its address refuses the command,
    as the pick, which asks the same next, would.
    """
    if runtime.record.binding is None:
        return frozenset()
    # agent-browser starts Chrome itself off macOS, so there its address is asked for.
    browser = runtime.chrome.endpoint if runtime.chrome is not None else await browser_endpoint(run, PAGES_UNREADABLE)
    try:
        return await asyncio.to_thread(_page_ids, browser, WATCH_TIMEOUT)
    except Exception as exc:  # noqa: BLE001 - as any failure of the watch itself: it marks, and the command goes on
        logger.info("the pages open before an agent command couldn't be listed ({})", type(exc).__name__)
        return frozenset()


async def _ignore_url(_url: object) -> None:
    pass


class PageWatch:
    """One agent command's watch: start it before the command runs, settle it before the pane gets the page back."""

    def __init__(self, mark: Callable[[str], None], timeout: float, done: Callable[[], None] = lambda: None,
                 on_url: Callable[[object], Awaitable[None]] = _ignore_url) -> None:
        self._mark, self._timeout, self._done = mark, timeout, done
        self.on_url = on_url
        self._cdp: CdpClient | None = None
        self._listener: asyncio.Task[dict] | None = None
        self._answer: int | None = None
        self._settled = False
        self._endpoint, self._pages = "", frozenset[str]()
        self.page_closed = False  # once settled: whether a page that was open at the start has gone

    async def start(self, endpoint: str, before: frozenset[str] | None = None) -> None:
        """Mark the current document and watch for the next ones; on any failure mark every document. ``before`` is
        pages_open's list; a page opened since marks every document too, even if it closes before the command ends."""
        try:
            self._endpoint, self._cdp = endpoint, CdpClient(endpoint)  # silent by default: no frame reaches a log
            await asyncio.wait_for(self._open(self._cdp, before), self._timeout)
        except BaseException as exc:
            self._fail(exc)
            await self._close()
            if not isinstance(exc, Exception):
                raise

    async def _open(self, cdp: CdpClient, before: frozenset[str] | None) -> None:
        await cdp.__aenter__()
        await cdp.call("Page.enable")
        frame = ((await cdp.call("Page.getFrameTree")).get("frameTree") or {}).get("frame")
        self._mark(_loader(frame))
        if isinstance(frame, dict):
            await self.on_url(frame.get("url"))
        self._pages = await asyncio.to_thread(_page_ids, self._endpoint, self._timeout)
        if before is not None and self._pages - before - {self._endpoint.rpartition("/")[2]}:
            self._mark(ANY_DOCUMENT)
            logger.info("a page opened as an agent command picked its page; its page watch marks every document of the session")
        self._listener = asyncio.create_task(self._listen(cdp))

    async def _listen(self, cdp: CdpClient) -> dict:
        # The only reader of this socket once started; it also returns settle's final frame tree, so no
        # navigation event that arrives before that answer is lost.
        while True:
            message = json.loads(await cdp.socket.recv())
            params = message.get("params") or {}
            if message.get("method") == "Page.frameNavigated" and isinstance(params, dict):
                frame = params.get("frame")
                if not (isinstance(frame, dict) and frame.get("parentId")):
                    self._mark(_loader(frame))
                    if isinstance(frame, dict):
                        await self.on_url(frame.get("url"))
            elif self._answer is not None and message.get("id") == self._answer:
                return message

    async def settle(self, then: Callable[[], Awaitable[None]] | None = None) -> None:
        """Mark the end document once, never raising an ordinary error; then run `then` however it ends."""
        try:
            if not self._settled:
                self._settled = True
                try:
                    await self._finish()
                finally:
                    self._done()
        finally:
            if then is not None:
                await then()

    async def _finish(self) -> None:
        try:
            if self._cdp is None or self._listener is None:
                return
            answer, pages = await asyncio.wait_for(self._end_tree(self._cdp, self._listener), self._timeout)
            frame = ((answer.get("result") or {}).get("frameTree") or {}).get("frame")
            self._mark(_loader(frame))
            if isinstance(frame, dict):
                await self.on_url(frame.get("url"))
            self.page_closed = bool(self._pages - pages)
            if pages - self._pages:
                self._mark(ANY_DOCUMENT)
                logger.info("a page opened while an agent command ran; its page watch marks every document of the session")
        except BaseException as exc:
            self._fail(exc)
            if not isinstance(exc, Exception):
                raise
        finally:
            await self._close()

    async def _end_tree(self, cdp: CdpClient, listener: asyncio.Task[dict]) -> tuple[dict, frozenset[str]]:
        self._answer = cdp.next_request()
        await cdp.send("Page.getFrameTree")
        answer = await asyncio.shield(listener)
        return answer, await asyncio.to_thread(_page_ids, self._endpoint, self._timeout)

    def _fail(self, exc: BaseException) -> None:
        self._mark(ANY_DOCUMENT)
        logger.info("a page watch couldn't follow an agent command's page ({}); it marks every document of the session",
                 type(exc).__name__)

    async def _close(self) -> None:
        listener, cdp, self._listener, self._cdp = self._listener, self._cdp, None, None
        if listener is not None:
            listener.cancel()
        if cdp is not None and getattr(cdp, "socket", None) is not None:
            try:
                await cdp.__aexit__(None, None, None)
            except Exception as exc:  # noqa: BLE001 - the marks are already set; no close error changes them
                logger.info("an agent command's page watch didn't close cleanly ({})", type(exc).__name__)

    async def __aenter__(self) -> PageWatch:
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.settle()


class NoWatch(PageWatch):
    """A command its caller has no need to watch (for capture: one that can't type, or one from the pane)."""

    def __init__(self) -> None:
        super().__init__(lambda _loader: None, 0)
        self._settled = True
