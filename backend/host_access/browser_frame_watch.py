"""Record the storage key of each frame a recorded site shows in one Chrome, so the site's clear can delete by it.

``HintKeeper`` owns the connection to the browser and hands over what arrives on it: each page and frame attached, and
every message. While a site is recorded (``browser_grant_records``), each attached page and frame reports its
navigations here. For one on a recorded site this asks Chrome for its storage key and writes the key down.

Nothing here holds up the browser: an answer is matched by its id when it comes, never waited for; files are written on
a thread; and an error is logged by type and ends nothing. A frame whose key couldn't be read makes the site's record
partly watched, unless every page and frame around it is on the same site, where its own address is enough for the
clear. Of a frame's address only scheme, host and port are kept, and neither those nor a key reach a log.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Callable, Coroutine, Iterable, Iterator
from typing import TYPE_CHECKING, NamedTuple

from host_access import browser_grant_records as records
from host_access.browser_domain import url_domain

if TYPE_CHECKING:
    from host_access.browser_cdp import CdpClient

log = logging.getLogger(__name__)
Note = tuple[Callable[[str, str], None] | None, str]  # what to tell browser_grant_records; None: a key to record


class _Frame(NamedTuple):
    session: str
    parent: str | None  # None for a page's own frame; "" when the frame around it isn't known
    domain: str | None


class _Asked(NamedTuple):
    """A storage key asked for and not answered yet."""

    session: str
    domain: str
    origin: str
    by_address: bool  # every page and frame around it is on its site, so its address finds its data


class _Step(NamedTuple):
    """Page events or a frame tree asked for and not answered yet."""

    session: str
    domain: str | None  # the site the session showed, when known


def _walk(tree: dict) -> Iterator[dict]:
    yield tree["frame"]
    for child in tree.get("childFrames") or ():
        yield from _walk(child)


class FrameWatch:
    """The frames of one Chrome, for the sites recorded on ``profile``."""

    def __init__(self, profile: str) -> None:
        self._profile = profile
        self._domains: frozenset[str] = frozenset()  # the recorded ones; events are on only while there are any
        self._cdp: CdpClient | None = None
        self._lost = False
        self._sessions: dict[str, bool] = {}  # attached pages and frames, and whether each is a frame
        self._frames: dict[str, _Frame] = {}
        self._asked: dict[int, _Asked] = {}
        self._steps: dict[int, _Step] = {}
        self._notes: asyncio.Queue[Note] = asyncio.Queue()
        self._tasks: set[asyncio.Task[None]] = set()

    async def start(self) -> None:
        """Learn the recorded sites, now and as they change. Called before the browser is connected."""
        self._loop = asyncio.get_running_loop()
        self._keep(self._write())
        try:
            await asyncio.to_thread(records.listen, self._profile, self._told)
        except Exception as exc:  # noqa: BLE001 - an unreadable site record stops the launch in its own check
            log.warning("browser frame watch could not read the recorded sites (%s)", type(exc).__name__)

    async def stop(self) -> None:
        """Write down what was seen; an answer that never came counts as a frame missed."""
        with contextlib.suppress(Exception):
            await asyncio.to_thread(records.unlisten, self._profile, self._told)
        for session in list(self._sessions):
            self._detached(session)
        await self._notes.join()
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)

    async def written(self, domain: str) -> bool:
        """Wait until all that was seen is in the record; whether nothing of the site is still unanswered."""
        await self._notes.join()
        return self._cdp is not None and not self._steps and all(asked.domain != domain for asked in self._asked.values())

    def connected(self, cdp: CdpClient) -> None:
        self._cdp, self._lost = cdp, False

    def lost(self) -> None:
        """No connection: whatever the recorded sites' frames do from now on goes unseen."""
        self._cdp, self._lost = None, True
        for rows in (self._sessions, self._frames, self._asked, self._steps):
            rows.clear()
        self._missed(self._domains)

    async def attached(self, target: dict) -> None:
        """Watch an attached page or frame. A frame still held reports its first address once it is released."""
        info = target.get("targetInfo") or {}
        session, framed = target["sessionId"], info.get("type") == "iframe"
        self._sessions[session] = framed
        if not self._domains:
            return
        domain = url_domain(info.get("url")) if framed else None
        with self._reported():
            await self._step(session, "Page.enable", domain)
            if not target.get("waitingForDebugger"):
                await self._step(session, "Page.getFrameTree", domain)

    async def message(self, message: dict) -> None:
        with self._reported():
            method, params = message.get("method"), message.get("params") or {}
            if method == "Target.detachedFromTarget":
                self._detached(params["sessionId"])
            elif not self._domains:
                return
            elif method == "Page.frameNavigated":
                await self._show(message["sessionId"], params["frame"])
            elif method == "Page.frameDetached" and params.get("reason") != "swap":  # swap: it goes on in a new session
                self._frames.pop(params["frameId"], None)
            elif asked := self._asked.pop(message.get("id", 0), None):
                self._answered(asked, (message.get("result") or {}).get("storageKey"))
            elif step := self._steps.pop(message.get("id", 0), None):
                if "error" in message:
                    self._unseen(step)
                elif tree := message["result"].get("frameTree"):
                    for frame in _walk(tree):
                        await self._show(step.session, frame)

    def _told(self, domains: frozenset[str]) -> None:
        """From any thread, under the records lock: pass the recorded domains to the loop and return."""
        with contextlib.suppress(RuntimeError):  # The loop has closed.
            self._loop.call_soon_threadsafe(self._changed, domains)

    def _changed(self, domains: frozenset[str]) -> None:
        self._domains = domains
        if self._lost:
            self._missed(domains)
        elif self._cdp is not None:
            self._keep(self._follow())

    async def _follow(self) -> None:
        """Turn events on everywhere and then read the frames already open, or turn events off with no site recorded."""
        sessions = list(self._sessions)
        with self._reported():
            if self._domains:
                for method in ("Page.enable", "Page.getFrameTree"):
                    for session in sessions:
                        await self._step(session, method, None)
                return
            for rows in (self._frames, self._asked, self._steps):
                rows.clear()
            for session in sessions:
                if self._cdp is not None and not self._domains:
                    await self._cdp.send("Page.disable", session_id=session)

    async def _step(self, session: str, method: str, domain: str | None) -> None:
        if self._cdp is not None and session in self._sessions:
            self._steps[self._cdp.next_request()] = _Step(session, domain)
            await self._cdp.send(method, session_id=session)

    async def _show(self, session: str, frame: dict) -> None:
        """A page or frame shows this address now: ask for its storage key if the address is on a recorded site."""
        try:
            origin = records.site_origin(frame.get("url"))
        except ValueError:  # about:blank, data: and the like: it uses the data of whoever opened it, or none
            origin = ""
        domain = url_domain(origin)
        parent = frame.get("parentId") or ("" if self._sessions.get(session) else None)
        self._frames[frame["id"]] = _Frame(session, parent, domain)
        if domain is None or domain not in self._domains or self._cdp is None:
            return
        self._asked[self._cdp.next_request()] = _Asked(session, domain, origin, self._within(parent, domain))
        await self._cdp.send("Storage.getStorageKeyForFrame", session_id=session, frameId=frame["id"])

    def _within(self, parent: str | None, domain: str) -> bool:
        while parent is not None:
            around = self._frames.get(parent)
            if around is None or around.domain != domain:
                return False
            parent = around.parent
        return True

    def _answered(self, asked: _Asked, key: object) -> None:
        if isinstance(key, str) and key.split("^")[0].rstrip("/") == asked.origin:
            self._notes.put_nowait((None, key))
        elif asked.by_address:
            self._notes.put_nowait((records.observe, asked.origin))
        else:
            self._missed((asked.domain,))

    def _detached(self, session: str) -> None:
        """A page or frame went: what it was still asked for can't be answered any more."""
        self._sessions.pop(session, None)
        for ident in [ident for ident, asked in self._asked.items() if asked.session == session]:
            self._answered(self._asked.pop(ident), None)
        for ident in [ident for ident, step in self._steps.items() if step.session == session]:
            self._unseen(self._steps.pop(ident))
        for shown in [shown for shown, frame in self._frames.items() if frame.session == session]:
            del self._frames[shown]

    def _unseen(self, step: _Step) -> None:
        self._missed(self._domains if step.domain is None else self._domains & {step.domain})

    def _missed(self, domains: Iterable[str]) -> None:
        for domain in domains:
            self._notes.put_nowait((records.frame_missed, domain))

    @contextlib.contextmanager
    def _reported(self) -> Iterator[None]:
        """An error in the watch never reaches the connection's reader; the recorded sites count as partly watched."""
        try:
            yield
        except Exception as exc:  # noqa: BLE001 - logged by type only: an error can quote an address
            log.warning("browser frame watch missed a step (%s)", type(exc).__name__)
            self._missed(self._domains)

    async def _write(self) -> None:
        while True:
            notes = [await self._notes.get()]
            while not self._notes.empty():
                notes.append(self._notes.get_nowait())
            try:
                await asyncio.to_thread(self._record, dict.fromkeys(notes))
            except Exception as exc:  # noqa: BLE001 - the next note is still written
                log.warning("browser frame watch could not write (%s)", type(exc).__name__)
            finally:
                for _ in notes:
                    self._notes.task_done()

    def _record(self, notes: Iterable[Note]) -> None:
        notes = list(notes)
        records.observe_frames(self._profile, [key for tell, key in notes if tell is None])
        for tell, value in notes:
            if tell is not None:
                tell(self._profile, value)

    def _keep(self, work: Coroutine[object, object, None]) -> None:
        task = asyncio.create_task(work)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
