"""The frames of a recorded site, watched over the keeper's connection: which keys are recorded, and when it says it missed one."""
from __future__ import annotations

import asyncio
import json
import logging
import threading
from types import SimpleNamespace
from unittest.mock import ANY, AsyncMock, Mock

import pytest

from host_access import browser_grant_cleanup as cleanup, browser_grant_records as records, browser_ua_hints
from host_access.browser_chrome import ChromeProcess
from host_access.browser_frame_watch import FrameWatch
from host_access.browser_site_clear import NO_STORAGE
from host_access.browser_ua_hints import PageKeeper

SITE = "https://login.example.com"
KEY = f"{SITE}/^0https://outer.org"
MEMORY = (records._states, records._grants, records._generation, records._fences, records._watched, records._listeners)


@pytest.fixture(autouse=True)
def memory():
    for rows in MEMORY:
        rows.clear()
    yield
    for rows in MEMORY:
        rows.clear()


class _Cdp:
    """The sending half of the keeper's connection. Each request is kept; the test answers it when it wants to."""

    def __init__(self) -> None:
        self.sent: list[tuple[str | None, str, dict]] = []

    def next_request(self) -> int:
        return len(self.sent) + 1

    async def send(self, method: str, *, session_id: str | None = None, **params: object) -> int:
        self.sent.append((session_id, method, params))
        return len(self.sent)

    def to(self, session: str) -> list[str]:
        return [method for target, method, _ in self.sent if target == session]


class World:
    def __init__(self, profile: str) -> None:
        self.profile, self.cdp, self.watch, self.answered = profile, _Cdp(), FrameWatch(profile), 0

    async def page(self, session: str = "page", **target) -> None:
        await self.watch.attached({"sessionId": session, "targetInfo": {"type": "page", "url": "about:blank"}, **target})

    async def frame(self, session: str = "frame", url: str = "", *, ident: str = "F", around: str = "page", held: bool = True) -> None:
        await self.watch.attached({"sessionId": session, "waitingForDebugger": held,
                                   "targetInfo": {"type": "iframe", "url": url, "targetId": ident}}, around)

    async def tells(self, method: str, session: str | None = None, **params) -> None:
        await self.watch.message({"method": method, "sessionId": session, "params": params})

    async def shows(self, session: str, ident: str, url: str, parent: str | None = None) -> None:
        frame = {"id": ident, "url": url, **({"parentId": parent} if parent else {})}
        await self.watch.message({"method": "Page.frameNavigated", "sessionId": session, "params": {"frame": frame}})

    async def answer(self, *, key: object = KEY, tree: dict | None = None, refused: str | None = None) -> None:
        """Answer every request sent since the last time, in order; ``refused`` is Chrome's error for a key."""
        while self.answered < len(self.cdp.sent):
            session, method, _ = self.cdp.sent[self.answered]
            self.answered += 1
            result = {"Storage.getStorageKeyForFrame": {"storageKey": key}, "Page.getFrameTree": {"frameTree": tree}}.get(method, {})
            failed = refused is not None and method == "Storage.getStorageKeyForFrame"
            await self.watch.message({"id": self.answered, "sessionId": session,
                                      **({"error": {"code": -32000, "message": refused}} if failed else {"result": result})})

    async def recorded(self) -> tuple[tuple[str, ...], bool]:
        settled = await self.watch.written("example.com")
        keys, watched = records.frames(self.profile, "example.com")
        return keys, watched and settled


@pytest.fixture
async def world(tmp_path):
    made = World(str(tmp_path / "profile"))
    records.arm(made.profile, SITE)
    await made.watch.start()
    made.watch.connected(made.cdp)  # type: ignore[arg-type]
    yield made
    await made.watch.stop()


async def test_a_frame_of_the_recorded_site_has_its_key_recorded_and_no_other_frame_is_asked(world):
    await world.page()
    await world.shows("page", "P", "https://outer.org/shop")
    await world.frame()
    await world.shows("frame", "F", f"{SITE}/sign-in", parent="P")
    await world.shows("other", "G", "https://ads.net/", parent="P")
    asked = [(session, params) for session, method, params in world.cdp.sent if method == "Storage.getStorageKeyForFrame"]
    assert asked == [("frame", {"frameId": "F"})]
    assert await world.recorded() == ((), False)  # not answered yet
    await world.answer()
    assert await world.recorded() == ((KEY,), True)


async def test_a_held_frame_gets_events_and_a_page_that_was_not_held_is_read_too(world):
    await world.frame()
    await world.page()
    assert world.cdp.to("frame") == ["Page.enable"]
    assert world.cdp.to("page") == ["Page.enable", "Page.getFrameTree"]


async def test_with_no_site_recorded_nothing_is_asked_and_arming_reads_what_is_open(tmp_path):
    world = World(str(tmp_path / "profile"))
    await world.watch.start()
    world.watch.connected(world.cdp)  # type: ignore[arg-type]
    await world.page()
    await world.frame()
    await world.shows("frame", "F", SITE)
    assert world.cdp.sent == []
    await asyncio.to_thread(records.arm, world.profile, SITE)
    await _until(lambda: len(world.cdp.sent) == 4)
    assert [method for _, method, _ in world.cdp.sent] == ["Page.enable"] * 2 + ["Page.getFrameTree"] * 2  # events on first
    await world.answer(tree={"frame": {"id": "P", "url": "https://outer.org/"},
                             "childFrames": [{"frame": {"id": "F", "parentId": "P", "url": SITE}}]})
    assert await world.recorded() == ((KEY,), True)
    assert records.complete(world.profile, "example.com", records.end(world.profile, SITE))
    await _until(lambda: world.cdp.to("page")[-1] == "Page.disable" and world.cdp.to("frame")[-1] == "Page.disable")
    await world.watch.stop()
    assert records._listeners == {}


@pytest.mark.parametrize("key", [None, "https://outer.org/", "https://login.example.com.evil.org/^0https://outer.org", 7])
async def test_a_key_that_is_not_the_frames_own_counts_as_missed(world, key):
    await world.page()
    await world.shows("page", "P", "https://outer.org/")
    await world.shows("frame", "F", SITE, parent="P")
    await world.answer(key=key)
    assert await world.recorded() == ((), False)


@pytest.mark.parametrize(("middle", "watched"), [("https://www.example.com/", True), ("https://outer.org/", False), (None, False)])
async def test_an_unread_key_is_covered_by_the_address_only_with_the_site_all_around(world, middle, watched):
    """The site inside another site inside the site has saved data of its own, which no address finds."""
    await world.page()
    await world.shows("page", "P", "https://example.com/")
    await world.answer(key="https://example.com/")
    if middle:
        await world.shows("middle", "M", middle, parent="P")
        await world.answer(key="https://www.example.com/")
    await world.shows("frame", "F", f"{SITE}/x", parent="M")
    await world.answer(key=None)
    keys, seen = await world.recorded()
    assert seen is watched and (SITE in records.origins(world.profile, "example.com")) is watched


async def test_a_frame_that_goes_before_its_key_is_read_counts_as_missed(world):
    await world.frame()
    await world.answer()
    await world.shows("frame", "F", SITE, parent="P")
    await world.watch.message({"method": "Target.detachedFromTarget", "params": {"sessionId": "frame"}})
    await world.answer()  # too late: the answer to a request given up on changes nothing
    assert await world.recorded() == ((), False)


@pytest.mark.parametrize(("url", "watched"), [("https://ads.net/x", True), ("", False), (SITE, False)])
async def test_a_frame_that_goes_before_its_events_were_on_counts_unless_it_was_another_sites(world, url, watched):
    await world.frame(url=url)
    await world.watch.message({"method": "Target.detachedFromTarget", "params": {"sessionId": "frame"}})
    assert await world.recorded() == ((), watched)


CHANGED = [("Target.targetInfoChanged", {"targetInfo": {"targetId": "F"}}), ("Page.frameStoppedLoading", {"frameId": "F"})]
LAST = "https://ads.net/^0https://outer.org"  # the key of the address the frame showed before


async def _asked_too_early(world):
    await world.page()
    await world.frame()
    await world.shows("frame", "F", f"{SITE}/sign-in", parent="P")
    await world.answer(key=LAST)


@pytest.mark.parametrize(("method", "params"), CHANGED)
async def test_a_key_asked_for_before_the_frame_changed_over_is_asked_for_again(world, method, params):
    await _asked_too_early(world)
    assert await world.recorded() == ((), False)  # nothing of it is known yet
    await world.tells(method, "page", **params)
    await world.answer()
    assert await world.recorded() == ((KEY,), True)
    asked = len(world.cdp.sent)
    await world.tells(method, "page", **params)
    assert len(world.cdp.sent) == asked  # it has its key


async def test_a_key_is_asked_for_again_when_the_frame_changed_over_before_the_answer_came(world):
    await world.page()
    await world.frame()
    await world.shows("frame", "F", f"{SITE}/sign-in", parent="P")
    await world.tells("Page.frameStoppedLoading", "frame", frameId="F")
    await world.answer(key=LAST)  # the second answer is for another address too, and nothing more is asked
    assert world.cdp.to("frame").count("Storage.getStorageKeyForFrame") == 2
    assert await world.recorded() == ((), False)
    await world.tells("Page.frameStoppedLoading", "frame", frameId="F")
    await world.answer()
    assert await world.recorded() == ((KEY,), True)


@pytest.mark.parametrize("when", ["after its answer", "before its answer"])
async def test_a_frame_that_has_no_saved_data_is_not_missed(world, when):
    await world.page()
    await world.frame()
    await world.shows("frame", "F", f"{SITE}/embed", parent="P")
    if when == "after its answer":
        await world.answer(refused=NO_STORAGE)
        assert await world.recorded() == ((), False)  # it could be about the address the frame showed before
    await world.tells("Page.frameStoppedLoading", "frame", frameId="F")
    await world.answer(refused=NO_STORAGE)
    assert await world.recorded() == ((), True)


@pytest.mark.parametrize("moves_on", ["before the answer", "after the answer", "before Chrome changed it over"])
async def test_no_saved_data_at_the_next_address_does_not_hide_a_key_that_was_never_read(world, moves_on):
    await world.page()
    await world.frame()
    await world.answer()
    await world.shows("frame", "F", f"{SITE}/sign-in", parent="P")
    if moves_on != "before Chrome changed it over":
        await world.answer(key=LAST)
        await world.tells("Page.frameStoppedLoading", "frame", frameId="F")  # asked again, now about this address
    if moves_on != "after the answer":
        await world.shows("frame", "F", "data:text/html,next", parent="P")
    world.answered += 1
    assert world.answered == len(world.cdp.sent)
    await world.watch.message({"id": world.answered, "error": {"code": -32000, "message": NO_STORAGE}})
    if moves_on == "after the answer":
        await world.shows("frame", "F", "data:text/html,next", parent="P")
    await world.tells("Page.frameStoppedLoading", "frame", frameId="F")
    await world.answer(refused=NO_STORAGE)
    assert await world.watch.written("example.com")  # settled: nothing is left to ask
    assert records.frames(world.profile, "example.com") == ((), False)


async def test_no_saved_data_at_the_last_address_does_not_hide_the_key_of_this_one(world):
    await world.page()
    await world.frame()
    await world.shows("frame", "F", f"{SITE}/sign-in", parent="P")
    await world.answer(refused=NO_STORAGE)
    await world.tells("Page.frameStoppedLoading", "frame", frameId="F")
    await world.answer()
    assert await world.recorded() == ((KEY,), True)


@pytest.mark.parametrize(("refused", "watched"), [(NO_STORAGE, True), ("Frame tree node for given frame not found", False)])
async def test_a_frame_already_open_is_missed_only_when_its_key_could_not_be_read(world, refused, watched):
    await world.page()
    await world.answer(refused=refused, tree={"frame": {"id": "P", "url": "https://outer.org/"},
                                              "childFrames": [{"frame": {"id": "F", "parentId": "P", "url": SITE}}]})
    assert await world.recorded() == ((), watched)


@pytest.mark.parametrize(("outer", "inner"), [("http", "https"), ("https", "http")])
@pytest.mark.parametrize("first", ["early", "refused"])
async def test_a_frame_is_inside_its_own_site_only_when_the_scheme_matches_too(world, outer, inner, first):
    page, own = f"{outer}://www.example.com/", f"{inner}://login.example.com/^0{outer}://example.com"
    await world.page()
    await world.shows("page", "P", page)
    await world.answer(key=page)
    await world.frame()
    await world.shows("frame", "F", f"{inner}://login.example.com/sign-in", parent="P")
    await world.answer(key=LAST if first == "early" else None)
    assert await world.recorded() == ((page,), False)
    await world.tells("Target.targetInfoChanged", "page", targetInfo={"targetId": "F"})
    await world.answer(key=own)
    keys, watched = await world.recorded()
    assert (set(keys), watched) == (({page, own}, True) if first == "early" else ({page}, False))


async def test_an_address_that_cannot_be_written_down_counts_as_missed(world, monkeypatch):
    await world.page()
    await world.shows("page", "P", "https://www.example.com/")
    await world.answer(key="https://www.example.com/")
    await world.shows("frame", "F", SITE, parent="P")
    assert records.frames(world.profile, "example.com")[1]
    monkeypatch.setattr(records, "_write", Mock(side_effect=OSError))
    await world.answer(key=None)
    assert await world.recorded() == (("https://www.example.com/",), False)
    assert records.origins(world.profile, "example.com") == []


async def test_a_key_still_too_early_is_asked_for_at_the_next_change(world):
    await _asked_too_early(world)
    await world.tells("Page.frameStoppedLoading", "frame", frameId="F")
    await world.answer(key=LAST)
    assert await world.recorded() == ((), False)
    await world.tells("Target.targetInfoChanged", "page", targetInfo={"targetId": "F"})
    await world.answer()
    assert await world.recorded() == ((KEY,), True)


@pytest.mark.parametrize("leaves", ["for another address", "its page", "with its session"])
async def test_a_frame_that_leaves_before_its_key_is_read_counts_as_missed_for_good(world, leaves):
    await _asked_too_early(world)
    if leaves == "for another address":
        await world.shows("frame", "F", "https://ads.net/", parent="P")
    elif leaves == "its page":
        await world.tells("Page.frameDetached", "page", frameId="F", reason="remove")
    else:
        await world.tells("Target.detachedFromTarget", "page", sessionId="frame")
        assert not await world.watch.written("example.com")  # Chrome can still attach it again
        await world.tells("Target.detachedFromTarget", sessionId="page")
    assert await world.watch.written("example.com")  # settled: nothing is left to ask
    assert records.frames(world.profile, "example.com") == ((), False)


async def test_a_held_frame_attached_again_before_it_showed_anything_is_not_missed(world):
    await world.page()
    await world.answer()
    await world.frame()
    await world.tells("Target.detachedFromTarget", "page", sessionId="frame")
    assert not await world.watch.written("example.com")
    await world.watch.attached({"sessionId": "again", "targetInfo": {"type": "iframe", "url": f"{SITE}/x", "targetId": "F"}})
    await world.tells("Page.frameDetached", "page", frameId="F", reason="swap")
    world.answered += 1  # the first session's request is never answered
    await world.answer(tree={"frame": {"id": "F", "parentId": "P", "url": f"{SITE}/x"}})
    assert await world.recorded() == ((KEY,), True)


@pytest.mark.parametrize("ends", ["removed after", "removed before", "with its page", "with the browser"])
async def test_a_held_frame_that_is_not_attached_again_counts_as_missed(world, ends):
    await world.page()
    await world.answer()
    await world.frame()
    if ends == "removed before":
        await world.tells("Page.frameDetached", "page", frameId="F", reason="remove")
    await world.tells("Target.detachedFromTarget", "page", sessionId="frame")
    if ends == "removed after":
        await world.tells("Page.frameDetached", "page", frameId="F", reason="remove")
    elif ends == "with its page":
        await world.tells("Target.detachedFromTarget", sessionId="page")
    elif ends == "with the browser":
        await world.watch.stop()
        assert records.frames(world.profile, "example.com") == ((), False)
        return
    assert await world.watch.written("example.com")  # settled
    assert records.frames(world.profile, "example.com") == ((), False)


async def _shown(world):
    """A page with a frame of the recorded site, which holds another site's frame; the key is recorded."""
    await world.page()
    await world.frame()
    await world.shows("frame", "F", SITE, parent="P")
    await world.frame("inner", ident="N", around="frame")
    await world.shows("inner", "N", "https://ads.net/", parent="F")
    await world.answer()
    assert await world.recorded() == ((KEY,), True)


async def test_a_page_whose_frames_are_let_go_is_partly_watched_until_they_are_attached_again(world):
    await _shown(world)
    await world.tells("Target.detachedFromTarget", "page", sessionId="frame")  # Chrome says nothing about the inner one
    assert await world.recorded() == ((KEY,), False)
    await world.frame("again", SITE, held=False)
    await world.frame("inner again", "https://ads.net/", ident="N", around="again", held=False)
    assert await world.recorded() == ((KEY,), False)  # attached, and not read yet
    session = {"again": {"id": "F", "parentId": "P", "url": SITE}, "inner again": {"id": "N", "parentId": "F", "url": "https://ads.net/"}}
    for ident, (target, method, _) in list(enumerate(world.cdp.sent, 1))[world.answered:]:
        tree = {"frameTree": {"frame": session[target]}} if method == "Page.getFrameTree" else {}
        world.answered = ident
        await world.watch.message({"id": ident, "sessionId": target, "result": tree})
    await world.answer()
    assert await world.recorded() == ((KEY,), True)


@pytest.mark.parametrize("ends", ["removed after", "removed before", "with its page", "into its page", "attached first"])
async def test_a_frame_whose_key_is_known_is_not_missed_when_it_goes(world, ends):
    await _shown(world)
    if ends == "removed before":
        await world.tells("Page.frameDetached", "page", frameId="F", reason="remove")
    elif ends == "attached first":
        await world.tells("Page.frameDetached", "frame", frameId="N", reason="remove")
        await world.frame("again", SITE, held=False)
        await world.answer(tree={"frame": {"id": "F", "parentId": "P", "url": SITE}})
        await world.answer()
    await world.tells("Target.detachedFromTarget", "page", sessionId="frame")
    if ends == "removed after":
        await world.tells("Page.frameDetached", "page", frameId="F", reason="remove")
    elif ends == "with its page":
        await world.tells("Target.detachedFromTarget", sessionId="page")
    elif ends == "into its page":
        await world.shows("page", "F", "https://outer.org/x", parent="P")
        await world.tells("Page.frameDetached", "page", frameId="N", reason="remove")
    assert await world.recorded() == ((KEY,), True)


async def _moves(world, url, *, attached_first=False, shown_first=False, early=False):
    """Chrome moves the frame to another process while its key is asked for: its session ends, and a new one shows `url`."""
    await world.page()
    await world.frame()
    await world.answer()
    await world.shows("frame", "F", f"{SITE}/x", parent="P")
    if early:
        await world.answer(key=LAST)
    if attached_first:
        await world.frame("again", url, held=False)
        if shown_first:
            await world.shows("again", "F", url, parent="P")
    await world.tells("Target.detachedFromTarget", "page", sessionId="frame")
    await world.tells("Target.targetInfoChanged", targetInfo={"targetId": "F"})
    assert not await world.watch.written("example.com")  # not read yet
    if not attached_first:
        await world.frame("again", url, held=False)
    if not shown_first:
        await world.shows("again", "F", url, parent="P")
    for ident, (target, method, _) in list(enumerate(world.cdp.sent, 1))[world.answered:]:
        world.answered = ident
        if target == "again":  # Chrome never answers what the ended session was asked
            tree = {"frame": {"id": "F", "parentId": "P", "url": url}}
            result = {"Page.getFrameTree": {"frameTree": tree}, "Storage.getStorageKeyForFrame": {"storageKey": KEY}}.get(method, {})
            await world.watch.message({"id": ident, "sessionId": target, "result": result})
    await world.answer()


ORDERS = [{}, {"attached_first": True}, {"attached_first": True, "shown_first": True}, {"early": True}]


@pytest.mark.parametrize("order", ORDERS, ids=["ended first", "attached first", "shown first", "answered too early"])
async def test_a_frame_that_moves_to_another_process_before_its_key_is_read_is_read_there(world, order):
    await _moves(world, f"{SITE}/x", **order)
    assert await world.recorded() == ((KEY,), True)
    assert ("frame", "Storage.getStorageKeyForFrame") not in [row[:2] for row in world.cdp.sent[4:]]  # its session has ended


@pytest.mark.parametrize("order", ORDERS, ids=["ended first", "attached first", "shown first", "answered too early"])
async def test_a_frame_that_moves_on_to_another_address_before_its_key_is_read_counts_as_missed(world, order):
    await _moves(world, "https://ads.net/", **order)
    assert await world.watch.written("example.com")  # settled
    assert records.frames(world.profile, "example.com") == ((), False)


@pytest.mark.parametrize("order", ["ended first", "attached first", "answered first", "loaded before it was attached"])
async def test_no_saved_data_in_the_new_session_does_not_hide_a_key_the_ended_one_never_gave(world, order):
    """The new session can show another document of the same address, one with no saved data of its own."""
    await world.page()
    await world.frame()
    await world.answer()
    await world.shows("frame", "F", f"{SITE}/x", parent="P")
    world.answered = len(world.cdp.sent)  # never answered
    loaded, ended = order == "loaded before it was attached", order in ("ended first", "loaded before it was attached")
    if ended:
        await world.tells("Target.detachedFromTarget", "page", sessionId="frame")
    await world.frame("again", SITE, held=not loaded)
    await world.answer(tree={"frame": {"id": "F", "parentId": "P", "url": f"{SITE}/sandboxed"}}, refused=NO_STORAGE)
    if not loaded:
        await world.shows("again", "F", f"{SITE}/sandboxed", parent="P")
        await world.tells("Page.frameStoppedLoading", "again", frameId="F")
    if order == "answered first":
        await world.answer(refused=NO_STORAGE)
    if not ended:
        await world.tells("Target.detachedFromTarget", "page", sessionId="frame")
    await world.answer(refused=NO_STORAGE)
    assert await world.watch.written("example.com")  # settled
    assert records.frames(world.profile, "example.com") == ((), False)


@pytest.mark.parametrize("ends", ["removed", "with its page", "into its page", "elsewhere in its page", "attached, with its page"])
async def test_a_frame_that_moves_and_does_not_come_back_before_its_key_is_read(world, ends):
    await world.page()
    await world.frame()
    await world.answer()
    await world.shows("frame", "F", SITE, parent="P")
    await world.tells("Target.detachedFromTarget", "page", sessionId="frame")
    world.answered = len(world.cdp.sent)  # the ended session's request is never answered
    if ends == "removed":
        await world.tells("Page.frameDetached", "page", frameId="F", reason="remove")
    elif ends in ("into its page", "elsewhere in its page"):
        await world.shows("page", "F", SITE if ends == "into its page" else "https://outer.org/x", parent="P")
        await world.answer()
    else:
        if ends.startswith("attached"):
            await world.frame("again", SITE, held=False)
        await world.tells("Target.detachedFromTarget", sessionId="page")
    assert await world.watch.written("example.com")  # settled
    assert records.frames(world.profile, "example.com") == (((KEY,), True) if ends == "into its page" else ((), False))


@pytest.mark.parametrize("ends", ["its page closes", "the frame is removed", "the browser stops"])
@pytest.mark.parametrize("order", ["the new one shows nothing", "the new one ends first"])
async def test_a_frame_whose_new_session_ends_too_before_a_key_is_read_counts_as_missed(world, order, ends):
    """Neither session gave the key, so the record must not say the frame was read."""
    await world.page()
    await world.frame()
    await world.answer()
    await world.shows("frame", "F", SITE, parent="P")
    world.answered = len(world.cdp.sent)  # never answered
    if order == "the new one shows nothing":
        await world.tells("Target.detachedFromTarget", "page", sessionId="frame")
        await world.frame("again", SITE)
        await world.answer()  # its events are on
        await world.tells("Target.detachedFromTarget", "page", sessionId="again")
    else:
        await world.frame("again", SITE)
        await world.answer()
        await world.shows("again", "F", SITE, parent="P")
        await world.tells("Target.detachedFromTarget", "page", sessionId="again")
        await world.tells("Target.detachedFromTarget", "page", sessionId="frame")
    assert not await world.watch.written("example.com")  # Chrome can still attach it again
    if ends == "the browser stops":
        await world.watch.stop()
    else:
        if ends == "its page closes":
            await world.tells("Target.detachedFromTarget", sessionId="page")
        else:
            await world.tells("Page.frameDetached", "page", frameId="F", reason="remove")
        assert await world.watch.written("example.com")  # settled
    assert records.frames(world.profile, "example.com") == ((), False)


async def test_a_page_that_never_stops_navigating_does_not_hold_up_the_wait(world):
    """What is seen while the wait writes is written too; what comes after that is for the next one."""
    await world.page()
    await world.shows("page", "P", "https://outer.org/")
    await world.frame()
    await world.answer()
    busy = True

    async def navigate():
        while busy:
            await world.shows("frame", "F", f"{SITE}/x", parent="P")
            await world.answer()
            await asyncio.sleep(0)

    page = asyncio.create_task(navigate())
    await _until(lambda: records.frames(world.profile, "example.com")[0] == (KEY,))
    try:
        await asyncio.wait_for(world.watch.written("example.com"), 10)
    finally:
        busy = False
        await page
    assert await world.recorded() == ((KEY,), True)


async def test_a_wait_and_a_second_stop_end_once_the_watch_has_stopped(world):
    await world.watch.stop()
    await asyncio.wait_for(world.watch.written("example.com"), 10)
    await asyncio.wait_for(world.watch.stop(), 10)


async def test_a_refused_step_counts_as_missed(world):
    await world.page()
    await world.watch.message({"id": 1, "sessionId": "page", "error": {"code": -32000, "message": "gone"}})
    await world.answer()
    assert await world.recorded() == ((), False)


async def test_an_error_in_the_watch_is_logged_by_type_and_goes_no_further(world, caplog):
    await world.watch.message({"method": "Page.frameNavigated", "sessionId": "page", "params": {"frame": {"url": f"{SITE}/?code=1"}}})
    assert await world.recorded() == ((), False)
    assert "missed a step (KeyError)" in caplog.text and "login." not in caplog.text


async def test_a_lost_connection_counts_as_missed_and_so_does_a_site_recorded_while_it_is_lost(world):
    world.watch.lost()
    assert await world.recorded() == ((), False)
    records.arm(world.profile, "https://later.net")
    await _until(lambda: records.frames(world.profile, "later.net") == ((), False))


async def test_an_answer_that_never_came_counts_as_missed_when_the_browser_closes(tmp_path):
    world = World(str(tmp_path / "profile"))
    records.arm(world.profile, SITE)
    await world.watch.start()
    world.watch.connected(world.cdp)  # type: ignore[arg-type]
    await world.frame()
    await world.answer()
    await world.shows("frame", "F", SITE, parent="P")
    await world.watch.stop()
    assert records.frames(world.profile, "example.com") == ((), False)


async def test_a_clear_waits_for_the_write_under_way_and_for_the_keys_that_came_during_it(world, monkeypatch):
    async def frame_key(name):
        await world.shows("frame", name, f"{SITE}/{name}", parent="P")
        await world.answer(key=f"{SITE}/^0https://{name}.org")

    started, go, save = threading.Event(), threading.Event(), records.frame_file.save

    def slow(*args):
        started.set()
        assert go.wait(10)
        save(*args)
    monkeypatch.setattr(records.frame_file, "save", slow)
    monkeypatch.setattr(cleanup, "emit_product_event", lambda *_args, **_kwargs: None)
    clear = AsyncMock()
    monkeypatch.setattr(cleanup.browser_site_clear, "clear", clear)
    runtime = SimpleNamespace(
        record=SimpleNamespace(profile=world.profile, site_profile=world.profile, copy_of=None, thread_id="thread", binding=None, show_window=True),
        action_lock=asyncio.Lock(), command_lock=asyncio.Lock(), attempt=None, leftover=False,
        chrome=SimpleNamespace(endpoint="ws://test", closed=False, frames=world.watch))
    owner = SimpleNamespace(_owner_lock=asyncio.Lock(), _grant_cleanup_lock=asyncio.Lock(), _sessions={"thread": runtime})
    await world.page()
    await world.shows("page", "P", "https://outer.org/")
    await world.frame()
    await world.answer()
    records.end(world.profile, SITE)

    await frame_key("first")
    assert await asyncio.to_thread(started.wait, 10)  # its write is under way
    clearing = asyncio.create_task(cleanup.clear_running(owner, world.profile, "example.com", "revoked"))
    await asyncio.sleep(0.05)
    await frame_key("second")
    await frame_key("third")
    await asyncio.sleep(0.05)
    assert not clearing.done() and not clear.await_count
    go.set()
    await asyncio.wait_for(clearing, 10)

    keys = tuple(sorted(f"{SITE}/^0https://{name}.org" for name in ("first", "second", "third")))
    clear.assert_awaited_once_with("ws://test", SITE, recorded_keys=keys, tabs=ANY)
    assert records.pending(world.profile) == {}


async def test_an_unreadable_site_record_stops_no_launch(tmp_path, caplog):
    watch = FrameWatch(str(tmp_path / "profile"))
    records._path(watch._profile).write_text("{")
    await watch.start()
    await watch.stop()
    assert "could not read the recorded sites (JSONDecodeError)" in caplog.text


async def _until(check) -> None:
    for _ in range(200):
        if check():
            return
        await asyncio.sleep(0.01)
    assert check()


class _Socket:
    """The browser's end of one connection: it answers what the keeper waits for, and a frame key when told to."""

    def __init__(self, *, keys: bool = True, around: str = "https://outer.org") -> None:
        self.sent: list[dict] = []
        self.inbox: asyncio.Queue[str | None] = asyncio.Queue()
        self.keys, self.around = keys, around

    def push(self, message: dict | None) -> None:
        self.inbox.put_nowait(None if message is None else json.dumps(message))

    async def send(self, raw: str) -> None:
        message = json.loads(raw)
        self.sent.append(message)
        method, session = message["method"], message.get("sessionId")
        if method == "Target.setAutoAttach" and session is None:
            self.push({"method": "Target.attachedToTarget",
                       "params": {"sessionId": "tab", "waitingForDebugger": False, "targetInfo": {"type": "page", "url": "https://outer.org/"}}})
        if method == "Storage.getStorageKeyForFrame" and not self.keys:
            return
        result = {"Storage.getStorageKeyForFrame": {"storageKey": f"{SITE}/^0{self.around}"}, "Page.getFrameTree": {"frameTree": {
            "frame": {"id": "P", "url": "https://outer.org/"},
            "childFrames": [{"frame": {"id": "F", "parentId": "P", "url": f"{SITE}/open?code=dummy#token=dummy"}}]}}}.get(method, {})
        self.push({"id": message["id"], "sessionId": session, "result": result})

    async def recv(self) -> str:
        if (raw := await self.inbox.get()) is None:
            raise ConnectionResetError
        return raw

    def __aiter__(self):
        return self

    __anext__ = recv

    async def close(self) -> None:
        pass

    def to(self, session: str) -> list[str]:
        return [message["method"] for message in self.sent if message.get("sessionId") == session]


@pytest.fixture
async def keep(tmp_path, monkeypatch):
    """Start a shown window's keeper on the sockets given, one for each time it connects."""
    profile = str(tmp_path / "profile")
    records.arm(profile, SITE)
    started = []

    async def start(*sockets):
        waiting = list(sockets)

        async def enter(client):
            if not waiting:
                raise ConnectionRefusedError
            client.socket = waiting.pop(0)
            return client
        monkeypatch.setattr(browser_ua_hints.CdpClient, "__aenter__", enter)
        watch = FrameWatch(profile)
        await watch.start()
        keeper = await PageKeeper.start("ws://browser", None, watch)
        started.append((keeper, watch))
        return profile, keeper, watch
    yield start
    for keeper, watch in started:
        if keeper is not None:
            await keeper.stop()
        await watch.stop()


async def test_a_shown_window_is_watched_without_changing_its_user_agent(keep):
    socket = _Socket()
    profile, _, watch = await keep(socket)
    await _until(lambda: records.frames(profile, "example.com") == ((KEY,), True))
    assert await watch.written("example.com")
    assert socket.to("tab") == ["Target.setAutoAttach", "Page.enable", "Page.getFrameTree", "Storage.getStorageKeyForFrame"]
    assert "Target.createBrowserContext" not in [message["method"] for message in socket.sent]


@pytest.mark.parametrize("ua, site_profile", [(None, True), ("UA", True), ("UA", False), (None, False)])
async def test_a_launched_chrome_watches_the_profile_its_sites_are_recorded_on_until_it_closes(monkeypatch, ua, site_profile):
    started = []

    class Watch:
        def __init__(self, profile):
            self.profile = profile

        async def start(self):
            started.append("watch")

        async def stop(self):
            started.append("watch stopped")

    async def start(endpoint, user_agent, frames, *, hidden):
        started.append((endpoint, user_agent, frames and frames.profile))
        return SimpleNamespace(stop=AsyncMock(side_effect=lambda: started.append("keeper stopped")))
    monkeypatch.setattr("host_access.browser_frame_watch.FrameWatch", Watch)
    monkeypatch.setattr(PageKeeper, "start", start)
    chrome = ChromeProcess(SimpleNamespace(returncode=0, wait=AsyncMock()), 1, 2, None, None, endpoint="ws://browser")
    monkeypatch.setattr(chrome, "_signal_group", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(chrome, "_group_present", lambda: False)
    await chrome._watch(ua, "saved" if site_profile else None, hidden=bool(ua))
    await chrome.close()
    watched, kept = ["watch"] if site_profile else [], bool(ua or site_profile)
    assert started == [*watched, *([("ws://browser", ua, "saved" if site_profile else None), "keeper stopped"] if kept else []),
                       *(["watch stopped"] if site_profile else [])]
    assert chrome.closed and chrome.frames is None and chrome.keeper is None


async def test_a_key_answer_that_never_comes_holds_up_no_other_frame(keep):
    socket = _Socket(keys=False)
    _, _, watch = await keep(socket)
    await _until(lambda: "Storage.getStorageKeyForFrame" in socket.to("tab"))
    socket.push({"method": "Target.attachedToTarget", "sessionId": "tab",
                 "params": {"sessionId": "next", "waitingForDebugger": True,
                            "targetInfo": {"type": "iframe", "url": SITE, "targetId": "N"}}})
    await _until(lambda: socket.to("next") == ["Target.setAutoAttach", "Page.enable", "Runtime.runIfWaitingForDebugger"])
    assert not await watch.written("example.com")


async def test_a_worker_that_comes_and_goes_changes_nothing_recorded(keep):
    socket = _Socket()
    profile, keeper, watch = await keep(socket)
    await _until(lambda: records.frames(profile, "example.com") == ((KEY,), True))
    socket.push({"method": "Target.attachedToTarget", "sessionId": "tab",
                 "params": {"sessionId": "worker", "waitingForDebugger": True,
                            "targetInfo": {"type": "worker", "url": f"{SITE}/w.js", "targetId": "W"}}})
    await _until(lambda: socket.to("worker") == ["Runtime.runIfWaitingForDebugger"])
    assert not watch.attached_to("worker")
    socket.push({"method": "Target.detachedFromTarget", "sessionId": "tab", "params": {"sessionId": "worker"}})
    await _until(lambda: keeper._caught_up and socket.inbox.empty())
    assert await watch.written("example.com") and records.frames(profile, "example.com") == ((KEY,), True)


async def test_each_dropped_connection_is_made_again_and_the_open_frames_are_read(keep):
    sockets = [_Socket(around=f"https://outer{number}.org") for number in range(4)]
    profile, keeper, watch = await keep(*sockets)
    for count, socket in enumerate(sockets, 1):
        await _until(lambda: len(records.frames(profile, "example.com")[0]) == count and keeper._caught_up)
        assert records.frames(profile, "example.com")[1] is (count == 1)  # still partly watched after a drop
        socket.push(None)
    await asyncio.wait_for(asyncio.shield(keeper._reader), 2)  # the browser can't be reached any more
    assert not await watch.written("example.com")


async def test_a_page_that_closes_before_it_answered_does_not_keep_the_connection_from_being_made_again(keep):
    first, second = _Socket(keys=False), _Socket()
    profile, keeper, _ = await keep(first, second)
    first.push({"method": "Target.attachedToTarget", "sessionId": "tab",
                "params": {"sessionId": "next", "waitingForDebugger": True,
                           "targetInfo": {"type": "iframe", "url": SITE, "targetId": "N"}}})
    first.push({"method": "Page.frameNavigated", "sessionId": "next", "params": {"frame": {"id": "N", "parentId": "P", "url": SITE}}})
    await _until(lambda: all("Storage.getStorageKeyForFrame" in first.to(session) for session in ("tab", "next")))
    assert not keeper._caught_up
    first.push({"method": "Target.detachedFromTarget", "params": {"sessionId": "tab"}})  # its frame's session ends unsaid
    await _until(lambda: keeper._caught_up)
    first.push(None)
    await _until(lambda: records.frames(profile, "example.com")[0] == (KEY,))
    assert second.to("tab")


async def test_a_connection_that_drops_before_everything_open_is_read_is_not_made_again(keep, caplog):
    """What ended it could end each one after it too."""
    first, second, third = _Socket(), _Socket(keys=False), _Socket()
    profile, keeper, watch = await keep(first, second, third)
    await _until(lambda: keeper._caught_up)
    first.push(None)
    await _until(lambda: "Storage.getStorageKeyForFrame" in second.to("tab"))
    second.push(None)
    await asyncio.wait_for(asyncio.shield(keeper._reader), 2)
    assert third.sent == []
    assert "browser page connection not made again, so no watch on recorded sites' frames" in caplog.text
    assert not await watch.written("example.com") and records.frames(profile, "example.com") == ((KEY,), False)


async def test_a_shown_windows_failed_connection_says_what_it_goes_without(keep, caplog):
    _, keeper, _ = await keep()
    assert keeper is None
    assert "browser page connection not made, so no watch on recorded sites' frames (ConnectionRefusedError)" in caplog.text


async def test_a_browser_that_cannot_be_reached_again_only_leaves_the_record_partial(keep):
    socket = _Socket()
    profile, keeper, watch = await keep(socket)
    await _until(lambda: records.frames(profile, "example.com") == ((KEY,), True))
    socket.push(None)
    await asyncio.wait_for(asyncio.shield(keeper._reader), 2)
    assert not await watch.written("example.com")
    assert records.frames(profile, "example.com") == ((KEY,), False)


async def test_an_address_leaves_its_path_query_and_fragment_behind(keep, tmp_path, caplog):
    with caplog.at_level(logging.DEBUG):
        _, _, watch = await keep(_Socket(keys=False))
        await _until(lambda: watch._asked)
    kept = "".join(path.read_text() for path in tmp_path.rglob("*") if path.is_file())
    for text in (kept, caplog.text, repr(watch._frames), repr(watch._asked)):
        assert "dummy" not in text and "/open" not in text
