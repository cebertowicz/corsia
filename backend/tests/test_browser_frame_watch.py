"""The frames of a recorded site, watched over the keeper's connection: which keys are recorded, and when it says it missed one."""
from __future__ import annotations

import asyncio
import json
import logging

import pytest

from host_access import browser_grant_records as records, browser_ua_hints
from host_access.browser_frame_watch import FrameWatch
from host_access.browser_ua_hints import HintKeeper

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

    async def frame(self, session: str = "frame", url: str = "") -> None:
        await self.watch.attached({"sessionId": session, "waitingForDebugger": True, "targetInfo": {"type": "iframe", "url": url}})

    async def shows(self, session: str, ident: str, url: str, parent: str | None = None) -> None:
        frame = {"id": ident, "url": url, **({"parentId": parent} if parent else {})}
        await self.watch.message({"method": "Page.frameNavigated", "sessionId": session, "params": {"frame": frame}})

    async def answer(self, *, key: object = KEY, tree: dict | None = None) -> None:
        """Answer every request sent since the last time, in order."""
        while self.answered < len(self.cdp.sent):
            session, method, _ = self.cdp.sent[self.answered]
            self.answered += 1
            result = {"Storage.getStorageKeyForFrame": {"storageKey": key}, "Page.getFrameTree": {"frameTree": tree}}.get(method, {})
            await self.watch.message({"id": self.answered, "sessionId": session, "result": result})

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

    def __init__(self, *, keys: bool = True) -> None:
        self.sent: list[dict] = []
        self.inbox: asyncio.Queue[str | None] = asyncio.Queue()
        self.keys = keys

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
        result = {"Storage.getStorageKeyForFrame": {"storageKey": KEY}, "Page.getFrameTree": {"frameTree": {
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
        keeper = await HintKeeper.start("ws://browser", None, watch)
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


async def test_a_key_answer_that_never_comes_holds_up_no_other_frame(keep):
    socket = _Socket(keys=False)
    _, _, watch = await keep(socket)
    await _until(lambda: "Storage.getStorageKeyForFrame" in socket.to("tab"))
    socket.push({"method": "Target.attachedToTarget", "sessionId": "tab",
                 "params": {"sessionId": "next", "waitingForDebugger": True, "targetInfo": {"type": "iframe", "url": SITE}}})
    await _until(lambda: socket.to("next") == ["Target.setAutoAttach", "Page.enable", "Runtime.runIfWaitingForDebugger"])
    assert not await watch.written("example.com")


async def test_a_dropped_connection_is_made_again_once_and_the_open_frames_are_read(keep, caplog):
    first, second = _Socket(keys=False), _Socket()
    with caplog.at_level(logging.INFO):
        profile, keeper, _ = await keep(first, second)
        first.push(None)
        await _until(lambda: records.frames(profile, "example.com") == ((KEY,), False))  # read, and still partly watched
        second.push(None)
        await asyncio.wait_for(asyncio.shield(keeper._reader), 2)
    assert caplog.text.count("connected again") == 1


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
