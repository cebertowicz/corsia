"""Record the storage key of each frame a recorded site shows in one Chrome, so the site's clear can delete by it.

``PageKeeper`` owns the connection to the browser and hands over what arrives on it: each page and frame attached, and
every message. While a site is recorded (``browser_grant_records``), each attached page and frame reports its
navigations here. For one on a recorded site this asks Chrome for its storage key and writes the key down.

Nothing here holds up the browser: an answer is matched by its id when it comes, never waited for; files are written on
a thread; and an error is logged by type and ends nothing. A frame can report a new address before Chrome has changed
over to it, and the answer is then still about the last address: it is asked for again once Chrome reports the change. A
frame with no storage key of its own (a sandboxed one) has no saved data, so nothing of it is missed. One whose key
couldn't be read makes the site's record partly watched, unless every page and frame around it is on the same site,
scheme included, where its own address is enough for the clear. Of a frame's address only scheme, host and port are kept,
and neither those nor a key reach a log.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Callable, Collection, Coroutine, Iterable, Iterator
from typing import TYPE_CHECKING, NamedTuple

from host_access import browser_grant_records as records
from host_access.browser_domain import url_domain
from host_access.browser_site_clear import NO_STORAGE
from host_access.browser_tab_history import TabNotes

if TYPE_CHECKING:
    from host_access.browser_cdp import CdpClient

log = logging.getLogger(__name__)
Note = tuple[Callable[[str, str], None] | None, str]  # what to tell browser_grant_records; None: a key to record
_CHANGED = {"Target.targetInfoChanged", "Page.frameStoppedLoading"}  # sent once Chrome shows a frame's new address


class _Frame(NamedTuple):
    session: str
    parent: str | None  # None for a page's own frame; "" when the frame around it isn't known
    origin: str  # "" for an address without one
    changed: bool  # Chrome has changed it over to this address, so what it answers from now on is about this one

    @property
    def site(self) -> tuple[str, str | None]:
        return _site(self.origin)


class _Asked(NamedTuple):
    """A storage key asked for and not answered yet, or answered for another address."""

    session: str
    frame: str
    domain: str
    origin: str
    by_address: bool  # every page and frame around it is on its site, so its address finds its data
    changed: bool  # asked once Chrome had changed the frame over to the address
    twice: bool = False  # asked again after Chrome said the frame has no storage key


class _Step(NamedTuple):
    """Page events or a frame tree asked for and not answered yet."""

    session: str
    domain: str | None  # the site the session showed, when known


class _Attached(NamedTuple):
    """A session of this connection, on a page or on a frame."""

    frame: str | None = None  # None for a page
    around: str | None = None  # the session it attached under; None for a page
    inside: str | None = None  # that session's frame; None for a page's
    removed: bool = False  # the frame has left its page; its session is about to end
    tab: str | None = None  # the page it is, or is in


class _Away(NamedTuple):
    """A frame whose session ended while its page is open: Chrome can attach it again, and is not watching it until then."""

    around: str  # the session of the page or frame it can be attached under again
    inside: str | None  # the frame it is in, when it is not the page's own
    domain: str | None  # the site it showed, when known
    shown: bool  # it had reported its address, so nothing is missed if it leaves


def _site(origin: str) -> tuple[str, str | None]:
    """Scheme and registrable domain: a frame counts as inside its own site only when both match."""
    return origin.partition(":")[0], url_domain(origin)


class FrameWatch:
    """The frames of one Chrome, for the sites recorded on ``profile``."""

    def __init__(self, profile: str) -> None:
        self._profile = profile
        self.tabs = TabNotes()
        self._domains: frozenset[str] = frozenset()  # the recorded ones; events are on only while there are any
        self._cdp: CdpClient | None = None
        self._lost = False
        self._sessions: dict[str, _Attached] = {}
        self._frames: dict[str, _Frame] = {}
        self._asked: dict[int, _Asked] = {}
        self._early: set[_Asked] = set()  # answered for another address; asked again when the frame changes
        self._steps: dict[int, _Step] = {}
        # Chrome attaches a held frame again as it shows its address, and every frame of a page again when PageKeeper has
        # that page let its frames go. The new session reads the frame; one that had shown nothing and goes was missed.
        self._away: dict[str, _Away] = {}
        self._notes: asyncio.Queue[Note | asyncio.Future[None]] = asyncio.Queue()  # a future: done once it is reached
        self._tasks: set[asyncio.Task[None]] = set()

    async def start(self) -> None:
        """Learn the recorded sites, now and as they change. Called before the browser is connected."""
        self._loop = asyncio.get_running_loop()
        self._writer = self._keep(self._write())
        try:
            await asyncio.to_thread(records.listen, self._profile, self._told)
            await asyncio.sleep(0)  # that thread queued _changed; a thread that ended at once is awaited without a turn
        except Exception as exc:  # noqa: BLE001 - an unreadable site record stops the launch in its own check
            log.warning("browser frame watch could not read the recorded sites (%s)", type(exc).__name__)

    async def stop(self) -> None:
        """Write down what was seen; an answer that never came counts as a frame missed."""
        with contextlib.suppress(Exception):
            await asyncio.to_thread(records.unlisten, self._profile, self._told)
        for session in list(self._sessions):
            self._detached(session, None)
        await self._reach()
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)

    async def written(self, domain: str) -> bool:
        """Wait until all that was seen is in the record; whether nothing of the site is still unanswered.

        It waits for what was seen before the call, and then for what was seen during that wait: not until nothing more
        comes, which a busy page could put off.
        """
        for _ in range(2):
            await self._reach()
        unread = (*self._asked.values(), *self._early)
        unseen = any(away.domain in (None, domain) for away in self._away.values())
        return self._cdp is not None and not self._steps and not unseen and all(asked.domain != domain for asked in unread)

    async def _reach(self) -> None:
        """Wait until every note queued so far is written, or the writer has stopped."""
        reached: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        self._notes.put_nowait(reached)
        await asyncio.wait({reached, self._writer}, return_when=asyncio.FIRST_COMPLETED)

    def attached_to(self, session: str) -> bool:
        return session in self._sessions

    def connected(self, cdp: CdpClient) -> None:
        self._cdp, self._lost = cdp, False

    def lost(self) -> None:
        """No connection: whatever the recorded sites' frames do from now on goes unseen."""
        self._cdp, self._lost = None, True
        for rows in (self._sessions, self._frames, self._asked, self._early, self._steps, self._away, self.tabs):
            rows.clear()
        self._missed(self._domains)

    async def attached(self, target: dict, around: str | None = None) -> None:
        """Watch a page, or a frame attached under the session ``around``. A held one reports its address once released."""
        with self._reported():
            info = target.get("targetInfo") or {}
            session, framed = target["sessionId"], info.get("type") == "iframe"
            outer = self._sessions.get(around or "", _Attached())
            self._sessions[session] = (_Attached(info["targetId"], around, outer.frame, tab=outer.tab) if framed
                                       else _Attached(tab=info.get("targetId")))
            if framed:
                self._away.pop(info["targetId"], None)
            if not self._domains:
                return
            domain = url_domain(info.get("url")) if framed else None
            await self._step(session, "Page.enable", domain)
            if not target.get("waitingForDebugger"):
                await self._step(session, "Page.getFrameTree", domain)

    async def message(self, message: dict) -> None:
        with self._reported():
            method, params = message.get("method"), message.get("params") or {}
            if method == "Target.detachedFromTarget":
                self._detached(params["sessionId"], message.get("sessionId"))
            elif not self._domains:
                return
            elif method == "Page.frameNavigated":
                self._replaced(message["sessionId"], params["frame"]["id"])
                await self._show(message["sessionId"], params["frame"])
            elif method in _CHANGED:
                await self._again(params.get("frameId") or params["targetInfo"]["targetId"])
            elif method == "Page.frameDetached" and params.get("reason") != "swap":  # swap: it goes on in a new session
                self._removed(params["frameId"])
            elif asked := self._asked.pop(message.get("id", 0), None):
                none = (message.get("error") or {}).get("message") == NO_STORAGE
                if none and asked.changed and not asked.twice:
                    # The answer can overtake the report that the frame has moved on, so it counts when it comes twice.
                    await self._ask(asked._replace(twice=True))
                    return
                self._answered(asked, (message.get("result") or {}).get("storageKey"), none=none)
                if not asked.changed and (shown := self._frames.get(asked.frame)) and shown.changed:
                    await self._again(asked.frame)  # it changed over while this answer was on its way
            elif step := self._steps.pop(message.get("id", 0), None):
                if "error" in message:
                    self._unseen(step.domain)
                elif tree := message["result"].get("frameTree"):
                    for tree in (trees := [tree]):  # each frame has told Chrome of its address before it is in the tree
                        await self._show(step.session, tree["frame"], changed=True)
                        trees.extend(tree.get("childFrames") or ())

    def _told(self, domains: frozenset[str]) -> None:
        """From any thread, under the records lock: pass the recorded domains to the loop and return."""
        with contextlib.suppress(RuntimeError):  # The loop has closed.
            self._loop.call_soon_threadsafe(self._changed, domains)

    def _changed(self, domains: frozenset[str]) -> None:
        self._domains = domains
        self.tabs.keep(domains)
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
            for rows in (self._frames, self._asked, self._early, self._steps, self._away):
                rows.clear()
            for session in sessions:
                if self._cdp is not None and not self._domains:
                    await self._cdp.send("Page.disable", session_id=session)

    async def _step(self, session: str, method: str, domain: str | None) -> None:
        if self._cdp is not None and session in self._sessions:
            self._steps[self._cdp.next_request()] = _Step(session, domain)
            await self._cdp.send(method, session_id=session)

    async def _show(self, session: str, frame: dict, *, changed: bool = False) -> None:
        """A page or frame shows this address now: ask for its storage key if the address is on a recorded site."""
        try:
            origin = records.site_origin(frame.get("url"))
        except ValueError:  # about:blank, data: and the like: it uses the data of whoever opened it, or none
            origin = ""
        domain = (site := _site(origin))[1]
        parent = frame.get("parentId") or ("" if self._sessions.get(session, _Attached()).frame else None)
        self._left(frame["id"])  # one that was away is now shown by the page around it
        self._frames[frame["id"]] = _Frame(session, parent, origin, changed)
        self._give_up(lambda asked: asked.frame == frame["id"] and asked.origin != origin)
        if domain is not None and domain in self._domains:
            self.tabs.shown(self._sessions.get(session, _Attached()).tab, domain)
            await self._ask(_Asked(session, frame["id"], domain, origin, self._within(parent, site), changed))

    async def _ask(self, asked: _Asked) -> None:
        if self._cdp is not None:
            self._asked[self._cdp.next_request()] = asked
            await self._cdp.send("Storage.getStorageKeyForFrame", session_id=asked.session, frameId=asked.frame)

    async def _again(self, frame: str) -> None:
        """Chrome has changed the frame over to its address: ask again for a key that was asked for before that."""
        if shown := self._frames.get(frame):
            self._frames[frame] = shown._replace(changed=True)
        for asked in [asked for asked in self._early if asked.frame == frame]:
            self._early.discard(asked)
            await self._ask(asked._replace(changed=True, twice=False))

    def _give_up(self, gone: Callable[[_Asked], bool]) -> None:
        """The frame left an address whose key was never read."""
        for asked in [asked for asked in self._early if gone(asked)]:
            self._early.discard(asked)
            self._missed((asked.domain,))

    def _within(self, parent: str | None, site: tuple[str, str | None]) -> bool:
        while parent is not None:
            around = self._frames.get(parent)
            if around is None or around.site != site:
                return False
            parent = around.parent
        return True

    def _answered(self, asked: _Asked, key: object, *, none: bool = False) -> None:
        """``none``: Chrome says the frame has no storage key, so no saved data either.

        That, or another address's key, tells nothing of this address once the frame shows another one.
        """
        here = (shown := self._frames.get(asked.frame)) is not None and shown.origin == asked.origin
        if isinstance(key, str) and key.split("^")[0].rstrip("/") == asked.origin:
            self._notes.put_nowait((None, key))
        elif asked.by_address:
            self._notes.put_nowait((records.observe, asked.origin))
        elif here and none and asked.changed:
            return
        elif here and (none or isinstance(key, str)) and asked.session in self._sessions:
            self._early.add(asked)
        else:
            self._missed((asked.domain,))

    def _removed(self, frame: str) -> None:
        """The frame left its page, so no new session will read it."""
        self._frames.pop(frame, None)
        self._give_up(lambda asked: asked.frame == frame)
        self._left(frame)
        for session in [session for session, one in self._sessions.items() if one.frame == frame]:
            self._sessions[session] = self._sessions[session]._replace(removed=True)
            for ident in [ident for ident, step in self._steps.items() if step.session == session]:
                self._unseen(self._steps.pop(ident).domain)
        for inner in [inner for inner, away in self._away.items() if away.inside == frame]:
            self._removed(inner)

    def _replaced(self, session: str, frame: str) -> None:
        """A new document: its last one's frames won't be attached again. One that had shown nothing may be the new one's."""
        own = self._sessions.get(session, _Attached())
        for inner, away in list(self._away.items()):
            if away.shown and (away.inside == frame or (away.around == session and frame in (own.frame, own.tab))):
                self._removed(inner)

    def _left(self, frame: str) -> None:
        """A frame that was away won't be attached again."""
        if (away := self._away.pop(frame, None)) and not away.shown:
            self._unseen(away.domain)

    def _detached(self, session: str, around: str | None) -> None:
        """A page or frame went: what it was still asked for can't be answered any more.

        ``around`` is the session of the page or frame that held it, which can still attach the frame again.
        """
        ended = self._sessions.pop(session, _Attached())
        if ended.frame is None:
            self.tabs.closed(ended.tab)
        if ended.removed or around not in self._sessions:
            around = None
        for inner in [inner for inner, one in self._sessions.items() if one.around == session]:
            self._detached(inner, around)  # Chrome ends these too, without saying so
        for frame, away in [(frame, away) for frame, away in self._away.items() if away.around == session]:
            if around is None:
                self._left(frame)
            else:
                self._away[frame] = away._replace(around=around)
        for ident in [ident for ident, asked in self._asked.items() if asked.session == session]:
            self._answered(self._asked.pop(ident), None)
        self._give_up(lambda asked: asked.session == session)
        reported = [frame for frame, shown in self._frames.items() if shown.session == session]
        steps = [self._steps.pop(ident) for ident in [ident for ident, step in self._steps.items() if step.session == session]]
        if ended.frame and around is not None and not (steps and reported):
            if (steps or reported) and all(one.frame != ended.frame for one in self._sessions.values()):
                known = self._frames.get(ended.frame)
                self._away[ended.frame] = _Away(around, (known and known.parent) or ended.inside,
                                                steps[0].domain if steps else None, shown=not steps)
        else:
            for step in steps:
                self._unseen(step.domain)
        for frame in reported:
            del self._frames[frame]

    def _unseen(self, domain: str | None) -> None:
        self._missed(self._domains if domain is None else self._domains & {domain})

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
            waiting = [await self._notes.get()]
            while not self._notes.empty():
                waiting.append(self._notes.get_nowait())
            try:
                if notes := dict.fromkeys(note for note in waiting if isinstance(note, tuple)):
                    await asyncio.to_thread(self._record, notes)
            except Exception as exc:  # noqa: BLE001 - the next note is still written
                log.warning("browser frame watch could not write (%s)", type(exc).__name__)
            finally:
                for note in waiting:
                    if not isinstance(note, tuple) and not note.done():
                        note.set_result(None)

    def _record(self, notes: Collection[Note]) -> None:
        records.observe_frames(self._profile, [key for tell, key in notes if tell is None])
        for tell, value in notes:
            if tell is not None:
                tell(self._profile, value)

    def _keep(self, work: Coroutine[object, object, None]) -> asyncio.Task[None]:
        task = asyncio.create_task(work)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task
