"""The headless browser's version details (#3897): what is filled, and that a held page is always released."""
from __future__ import annotations

import asyncio
import json
import logging

import pytest

from host_access import browser_chrome, browser_passkey_dialog, browser_ua_hints
from host_access.browser_cdp_targets import SETTINGS_PAGE
from host_access.browser_ua_hints import PageKeeper

BRANDS = [{"brand": "Not?A_Brand", "version": "24"}, {"brand": "Google Chrome", "version": "159"},
          {"brand": "Chromium", "version": "159"}]


class _Chrome:
    """A browser-level CDP socket that answers the keeper's calls and records every message sent.

    Its throwaway page is slow, as real Chrome's can be: it reads as blank (no brands) until the keeper has the answer
    to Page.navigate.
    """

    def __init__(self, *, fail_on: str | None = None) -> None:
        self.sent: list[dict] = []
        self.inbox: asyncio.Queue[str] = asyncio.Queue()
        self.fail_on = fail_on
        self.opening = 0  # the id of Page.navigate
        self.in_place = False
        self.closed = False

    def push(self, message: dict) -> None:
        self.inbox.put_nowait(json.dumps(message))

    async def send(self, raw: str) -> None:
        message = json.loads(raw)
        if message["method"] == self.fail_on:
            raise RuntimeError("send failed")
        self.sent.append(message)
        if "sessionId" in message and message["method"] not in ("Page.navigate", "Runtime.evaluate"):
            return  # page-session sends: the keeper never waits for these answers
        method, ident = message["method"], message["id"]
        if method == "Page.navigate":
            self.opening = ident
        if method == "Target.attachToTarget":
            self.push({"method": "Target.attachedToTarget", "params": {"sessionId": "throwaway", "waitingForDebugger": False}})
        if method == "Target.setAutoAttach":
            self.push({"method": "Target.attachedToTarget", "params": {"sessionId": "open-tab", "waitingForDebugger": False}})
        self.push({"id": ident, "result": {
            "Target.createBrowserContext": {"browserContextId": "ctx"},
            "Target.createTarget": {"targetId": "t"},
            "Target.attachToTarget": {"sessionId": "throwaway"},
            "Runtime.evaluate": {"result": {"value": json.dumps(BRANDS if self.in_place else None)}},
            "Browser.getVersion": {"product": "Chrome/159.0.8154.59"},
        }.get(method, {})})

    async def recv(self) -> str:
        raw = await self.inbox.get()
        self.in_place = self.in_place or json.loads(raw).get("id") == self.opening
        return raw

    def __aiter__(self):
        return self

    async def __anext__(self) -> str:
        return await self.inbox.get()

    async def close(self) -> None:
        self.closed = True

    def to(self, session: str) -> list[str]:
        return [message["method"] for message in self.sent if message.get("sessionId") == session]


@pytest.fixture
def chrome(monkeypatch):
    holder: dict[str, _Chrome] = {}

    async def enter(client):
        client.socket = holder["socket"]
        return client
    monkeypatch.setattr(browser_ua_hints.CdpClient, "__aenter__", enter)
    monkeypatch.setattr(browser_ua_hints.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(browser_ua_hints.platform, "mac_ver", lambda: ("26.1", ("", "", ""), "arm64"))
    monkeypatch.setattr(browser_ua_hints.platform, "machine", lambda: "arm64")
    return holder


def test_os_version_has_three_numeric_parts():
    assert browser_ua_hints.os_version("26.1") == "26.1.0"
    assert browser_ua_hints.os_version("6.8.0-1017-azure") == "6.8.0"
    assert browser_ua_hints.os_version("") == "0.0.0"


def test_architecture_names_arm_or_x86():
    assert [browser_ua_hints.architecture(m) for m in ("arm64", "aarch64", "x86_64", "AMD64")] == ["arm", "arm", "x86", "x86"]


def test_metadata_gives_the_full_version_to_brands_at_the_major(chrome):
    details = browser_ua_hints.metadata(BRANDS, "159.0.8154.59")
    assert details["fullVersionList"] == [{"brand": "Not?A_Brand", "version": "24.0.0.0"},
                                          {"brand": "Google Chrome", "version": "159.0.8154.59"},
                                          {"brand": "Chromium", "version": "159.0.8154.59"}]
    assert (details["platform"], details["platformVersion"], details["architecture"]) == ("macOS", "26.1.0", "arm")
    assert details["brands"] == BRANDS and details["mobile"] is False
    assert details["fullVersion"] == "159.0.8154.59" and details["formFactors"] == ["Desktop"]


def test_metadata_names_the_system_it_runs_on(monkeypatch):
    monkeypatch.setattr(browser_ua_hints.platform, "system", lambda: "Linux")
    monkeypatch.setattr(browser_ua_hints.platform, "release", lambda: "6.8.0-1017-azure")
    details = browser_ua_hints.metadata(BRANDS, "159.0.8154.59")
    assert (details["platform"], details["platformVersion"]) == ("Linux", "6.8.0")


async def test_every_new_page_is_filled_then_released(chrome):
    socket = chrome["socket"] = _Chrome()
    keeper = await PageKeeper.start("ws://browser", "UA")
    assert keeper is not None
    # The page open before start is filled but was never held; the throwaway page is left alone.
    assert socket.to("open-tab") == ["Emulation.setUserAgentOverride", "Target.setAutoAttach"]
    assert socket.to("throwaway") == ["Page.navigate", "Runtime.evaluate"]
    socket.push({"method": "Target.attachedToTarget", "params": {"sessionId": "popup", "waitingForDebugger": True}})
    socket.push({"method": "Target.attachedToTarget", "sessionId": "popup",
                 "params": {"sessionId": "frame", "waitingForDebugger": True, "targetInfo": {"type": "iframe"}}})
    await _drained(socket, lambda: "Runtime.runIfWaitingForDebugger" in socket.to("frame"))
    await keeper.stop()
    held = ["Emulation.setUserAgentOverride", "Target.setAutoAttach", "Runtime.runIfWaitingForDebugger"]
    assert socket.to("popup") == held and socket.to("frame") == held
    override = next(m for m in socket.sent if m.get("sessionId") == "popup")["params"]
    assert override["userAgent"] == "UA" and override["userAgentMetadata"]["platformVersion"] == "26.1.0"
    assert socket.closed


class _Frames:
    """Stands in for FrameWatch and keeps all the keeper hands over."""

    def __init__(self) -> None:
        self.told: list[dict] = []

    def connected(self, _cdp: object) -> None: ...

    def lost(self) -> None: ...

    def attached_to(self, _session: str) -> bool:
        return True

    async def attached(self, target: dict, _around: str | None = None) -> None:
        self.told.append(target)

    async def message(self, message: dict) -> None:
        self.told.append(message)


async def test_the_settings_page_a_clear_opens_is_let_go_at_once_and_kept_nowhere(chrome, caplog):
    socket, frames = _Chrome(), _Frames()
    chrome["socket"] = socket
    keeper = await PageKeeper.start("ws://browser", "UA", frames)  # type: ignore[arg-type]
    assert keeper is not None
    before = len(socket.sent)
    with caplog.at_level(logging.DEBUG):
        page = {"type": "page", "targetId": "settings", "url": SETTINGS_PAGE}
        socket.push({"method": "Target.attachedToTarget", "params": {"sessionId": "chromes", "targetInfo": page, "waitingForDebugger": True}})
        await _drained(socket, lambda: len(socket.sent) > before)
        # What was on its way when the keeper let go, a frame inside the page included.
        socket.push({"method": "Page.frameNavigated", "sessionId": "chromes", "params": {"frame": {"url": SETTINGS_PAGE}}})
        socket.push({"method": "Target.attachedToTarget", "sessionId": "chromes", "params": {"sessionId": "inside", "targetInfo": page}})
        socket.push({"method": "Target.detachedFromTarget", "params": {"sessionId": "chromes", "targetId": "settings"}})
        await _drained(socket)
        assert [(m["method"], m.get("sessionId"), m["params"]) for m in socket.sent[before:]] == [
            ("Target.detachFromTarget", None, {"sessionId": "chromes"})]
        # The next page is filled as ever, also when it is settings a person opened.
        for url in ("https://next.test/", "chrome://settings/content", "chrome://settings/content/siteDetails?site=https%3A%2F%2Fnext.test"):
            socket.push({"method": "Target.attachedToTarget", "params": {
                "sessionId": url, "targetInfo": {"type": "page", "targetId": url, "url": url}, "waitingForDebugger": False}})
            await _drained(socket, lambda url=url: "Target.setAutoAttach" in socket.to(url))
    await keeper.stop()
    assert SETTINGS_PAGE not in str(frames.told) and "chromes" not in str(frames.told) and "chrome:" not in caplog.text


@pytest.mark.parametrize("kind", ["worker", "worklet", "service_worker"])
@pytest.mark.parametrize("under", ["open-tab", "frame"])
async def test_a_held_worker_is_released_and_nothing_else(chrome, kind, under):
    socket = chrome["socket"] = _Chrome()
    keeper = await PageKeeper.start("ws://browser", "UA")
    assert keeper is not None
    socket.push({"method": "Target.attachedToTarget", "sessionId": under,
                 "params": {"sessionId": "held", "waitingForDebugger": True, "targetInfo": {"type": kind}}})
    await _drained(socket, lambda: bool(socket.to("held")))
    assert socket.to("held") == ["Runtime.runIfWaitingForDebugger"]
    # Refused because it has ended: the page or frame it was in is left as it is.
    before = len(socket.sent)
    socket.push({"id": socket.sent[-1]["id"], "error": {"code": GONE}})
    await _drained(socket)
    assert len(socket.sent) == before and keeper._releases == {}
    await keeper.stop()


async def test_every_kind_chrome_holds_inside_a_page_is_taken(chrome):
    """A kind the filter leaves out is held with nothing to release it. The first entry that matches a kind decides."""
    socket = chrome["socket"] = _Chrome()
    keeper = await PageKeeper.start("ws://browser", "UA")
    assert keeper is not None
    await keeper.stop()
    [inside] = [m["params"] for m in socket.sent if m["method"] == "Target.setAutoAttach" and m.get("sessionId") == "open-tab"]
    assert inside["waitForDebuggerOnStart"] is True

    def taken(kind: str) -> bool:
        return next(not row.get("exclude") for row in inside["filter"] if row.get("type", kind) == kind)
    assert all(taken(kind) for kind in ("iframe", "worker", "worklet", "service_worker", "a kind Chrome adds later"))
    assert not taken("shared_worker")


GONE = -32001
LET_GO = [{"autoAttach": False, "waitForDebuggerOnStart": False, "flatten": True}, browser_ua_hints._INSIDE]


@pytest.mark.parametrize(("under", "answer", "expected"), [
    ("page", {"error": {"code": GONE}}, LET_GO),  # refused as too late: the parent lets go, then attaches again
    ("page", {"error": {"code": -32000}}, []),
    ("page", {"result": {}}, []),
    (None, {"error": {"code": GONE}}, []),  # a page has no parent to let it go
])
async def test_only_a_frame_release_refused_as_too_late_goes_through_its_parent(chrome, under, answer, expected):
    socket = chrome["socket"] = _Chrome()
    keeper = await PageKeeper.start("ws://browser", "UA")
    assert keeper is not None
    socket.push({"method": "Target.attachedToTarget", **({"sessionId": under} if under else {}),
                 "params": {"sessionId": "held", "waitingForDebugger": True, "targetInfo": {"type": "iframe"}}})
    await _drained(socket, lambda: "Runtime.runIfWaitingForDebugger" in socket.to("held"))
    release = next(m["id"] for m in socket.sent if m["method"] == "Runtime.runIfWaitingForDebugger")
    before = len(socket.sent)
    socket.push({"id": release, **answer})
    await _drained(socket)
    sent = socket.sent[before:]
    assert [(m["method"], m["sessionId"], m["params"]) for m in sent] == [("Target.setAutoAttach", "page", p) for p in expected]
    # The same answer again, and a parent that refuses both messages, lead to nothing further.
    for request in [release, *(m["id"] for m in sent)]:
        socket.push({"id": request, "error": {"code": GONE}})
    await _drained(socket)
    assert len(socket.sent) == before + len(expected) and keeper._releases == {}
    await keeper.stop()


async def _drained(socket: _Chrome, done=lambda: True) -> None:
    """Wait until the keeper has read everything pushed so far and done() holds."""
    for _ in range(100):
        await asyncio.sleep(0.01)
        if socket.inbox.empty() and done():
            return
    raise AssertionError("the keeper did not get there")


PASSKEYS = "WebAuthn.enable"


async def test_a_hidden_browser_shows_no_passkey_dialog_on_any_page(chrome):
    """Set on each page before it runs. It holds for the page's frames too, so they aren't asked."""
    socket = chrome["socket"] = _Chrome()
    keeper = await PageKeeper.start("ws://browser", None, hidden=True)
    assert keeper is not None
    socket.push({"method": "Target.attachedToTarget", "params": {"sessionId": "popup", "waitingForDebugger": True}})
    socket.push({"method": "Target.attachedToTarget", "sessionId": "popup",
                 "params": {"sessionId": "frame", "waitingForDebugger": True, "targetInfo": {"type": "iframe"}}})
    await _drained(socket, lambda: "Runtime.runIfWaitingForDebugger" in socket.to("frame"))
    await keeper.stop()
    assert socket.to("open-tab").count(PASSKEYS) == 1 and PASSKEYS not in socket.to("frame")
    assert socket.to("popup") == [PASSKEYS, "Target.setAutoAttach", "Runtime.runIfWaitingForDebugger"]
    assert all(m["params"] == {"enableUI": False} for m in socket.sent if m["method"] == PASSKEYS)


async def test_a_shown_window_keeps_chromes_passkey_dialog(chrome):
    socket = chrome["socket"] = _Chrome()
    keeper = await PageKeeper.start("ws://browser", None, _Frames())  # type: ignore[arg-type]
    assert keeper is not None
    async with browser_ua_hints.CdpClient("ws://browser"):
        pass
    await _drained(socket)
    await keeper.stop()
    assert PASSKEYS not in [m["method"] for m in socket.sent]


async def test_the_passkey_setting_is_sent_again_once_another_connection_has_closed(chrome):
    """Chrome drops it from a page when any connection to that page ends, and each tap in the pane is a connection."""
    socket = chrome["socket"] = _Chrome()
    keeper = await PageKeeper.start("ws://browser", None, hidden=True)
    assert keeper is not None
    socket.push({"method": "Target.attachedToTarget", "params": {"sessionId": "gone", "waitingForDebugger": False}})
    await _drained(socket, lambda: PASSKEYS in socket.to("gone"))
    socket.push({"method": "Target.detachedFromTarget", "params": {"sessionId": "gone"}})
    await _drained(socket)
    for sent in (2, 3):
        async with browser_ua_hints.CdpClient("ws://browser"):
            await _drained(socket)
            assert socket.to("open-tab").count(PASSKEYS) == sent - 1  # not before it has closed
        await _drained(socket, lambda sent=sent: socket.to("open-tab").count(PASSKEYS) == sent)
    async with browser_ua_hints.CdpClient("ws://127.0.0.1:9/another-browser"):
        pass
    await _drained(socket)
    assert socket.to("open-tab").count(PASSKEYS) == 3 and socket.to("gone").count(PASSKEYS) == 1
    await keeper.stop()
    before = len(socket.sent)
    async with browser_ua_hints.CdpClient("ws://browser"):
        pass
    await asyncio.sleep(0.02)
    assert len(socket.sent) == before


async def test_the_passkey_setting_is_sent_again_also_when_a_close_was_cut_off(chrome):
    socket = chrome["socket"] = _Chrome()
    keeper = await PageKeeper.start("ws://browser", None, hidden=True)
    assert keeper is not None

    class _Stuck:
        async def close(self) -> None:
            raise asyncio.CancelledError
    client = await browser_ua_hints.CdpClient("ws://browser").__aenter__()
    client.socket = _Stuck()  # type: ignore[assignment]
    with pytest.raises(asyncio.CancelledError):
        await client.__aexit__()
    await _drained(socket, lambda: socket.to("open-tab").count(PASSKEYS) == 2)
    await keeper.stop()


async def test_a_keeper_that_could_not_start_or_was_followed_by_another_is_not_told_of_closes(chrome):
    chrome["socket"] = _Chrome(fail_on="Target.setAutoAttach")
    assert await PageKeeper.start("ws://browser", None, hidden=True) is None
    assert browser_passkey_dialog._hidden == {}
    chrome["socket"] = _Chrome()
    first = await PageKeeper.start("ws://browser", None, hidden=True)
    second = await PageKeeper.start("ws://browser", None, hidden=True)
    assert first is not None and second is not None
    told = dict(browser_passkey_dialog._hidden)
    await first.stop()  # the browser before it on this port, stopped late
    assert browser_passkey_dialog._hidden == told
    await second.stop()
    assert browser_passkey_dialog._hidden == {}


@pytest.mark.parametrize("ending", ["no watch to connect again for", "dropped with answers owed", "can't connect again"])
async def test_the_passkey_setting_is_not_sent_once_the_keepers_connection_has_ended_for_good(chrome, ending):
    """The browser runs on, and each tap closes a connection: every send to the ended one would be kept as unanswered."""
    socket = chrome["socket"] = _Chrome()
    frames = None if ending == "no watch to connect again for" else _Frames()
    keeper = await PageKeeper.start("ws://browser", None, frames, hidden=True)  # type: ignore[arg-type]
    assert keeper is not None and keeper._reader is not None
    if ending == "can't connect again":
        for request in list(keeper._cdp.unanswered):  # type: ignore[attr-defined]
            socket.push({"id": request, "result": {}})
        await _drained(socket, lambda: keeper._caught_up)
        del chrome["socket"]
    socket.inbox.put_nowait("not json")
    await asyncio.wait_for(asyncio.shield(keeper._reader), 1)
    sent, chrome["socket"] = len(socket.sent), _Chrome()
    async with browser_ua_hints.CdpClient("ws://browser"):
        pass
    await asyncio.sleep(0.02)
    assert len(socket.sent) == sent and browser_passkey_dialog._hidden == {}
    await keeper.stop()


@pytest.mark.parametrize("headless", [True, False])
async def test_every_hidden_browser_has_a_keeper_also_with_no_version_details_to_fill(monkeypatch, headless):
    started = []

    async def start(*args, **kwargs):
        started.append((args, kwargs))
    monkeypatch.setattr(PageKeeper, "start", start)
    owned = browser_chrome.ChromeProcess(None, 0, 0, None, None)  # type: ignore[arg-type]
    owned.endpoint = "ws://browser"
    await owned._watch(None, None, hidden=headless)
    assert started == ([(("ws://browser", None, None), {"hidden": True})] if headless else [])


async def test_a_held_page_is_released_when_setting_the_details_fails(chrome):
    socket = chrome["socket"] = _Chrome(fail_on="Emulation.setUserAgentOverride")
    keeper = PageKeeper(browser_ua_hints._Connection("ws://browser"), "UA", {})
    keeper._cdp.socket = socket  # type: ignore[assignment]
    with pytest.raises(RuntimeError):
        await keeper._fill({"sessionId": "held", "waitingForDebugger": True})
    assert socket.to("held") == ["Runtime.runIfWaitingForDebugger"]


async def test_start_fails_open_with_one_warning(chrome, caplog):
    socket = chrome["socket"] = _Chrome(fail_on="Target.createBrowserContext")
    with caplog.at_level(logging.WARNING, logger=browser_ua_hints.__name__):
        assert await PageKeeper.start("ws://browser", "UA") is None
    assert [r.getMessage() for r in caplog.records] == ["browser page connection not made, so no version details (RuntimeError)"]
    assert socket.closed


class _Silent(_Chrome):
    """A browser that stops answering once the throwaway page is open: no reply to the read or to the clean-up."""

    async def send(self, raw: str) -> None:
        if json.loads(raw)["method"] in ("Runtime.evaluate", "Target.disposeBrowserContext"):
            self.sent.append(json.loads(raw))
            return
        await super().send(raw)


async def test_a_browser_that_stops_answering_cannot_hold_the_start(chrome, monkeypatch, caplog):
    monkeypatch.setattr(browser_ua_hints, "BROWSER_CALL_TIMEOUT", 0.05)
    socket = chrome["socket"] = _Silent()
    with caplog.at_level(logging.WARNING, logger=browser_ua_hints.__name__):
        assert await asyncio.wait_for(PageKeeper.start("ws://browser", "UA"), 2) is None
    assert "Target.disposeBrowserContext" in [m["method"] for m in socket.sent]  # tried, then given up on
    assert [r.getMessage() for r in caplog.records] == ["browser page connection not made, so no version details (TimeoutError)"]
    assert socket.closed


async def test_a_reader_that_stops_closes_the_connection_and_says_so(chrome, caplog):
    socket = chrome["socket"] = _Chrome()
    keeper = await PageKeeper.start("ws://browser", "UA")
    assert keeper is not None and not socket.closed
    with caplog.at_level(logging.WARNING, logger=browser_ua_hints.__name__):
        socket.inbox.put_nowait("not json")
        await asyncio.wait_for(asyncio.shield(keeper._reader), 1)  # type: ignore[arg-type]
    # Closing releases anything still held for this connection; the stop is in the log, by type only.
    assert socket.closed
    assert [r.getMessage() for r in caplog.records] == ["browser page connection stopped, so no version details (JSONDecodeError)"]
    await keeper.stop()


async def test_closing_the_browser_stops_its_keeper(monkeypatch):
    class _Gone:
        pid, returncode = 4244, 0

        async def wait(self) -> int:
            return 0

    stopped = []

    class _Keeper:
        async def stop(self) -> None:
            stopped.append(True)

    monkeypatch.setattr(browser_chrome.os, "killpg", lambda *_: (_ for _ in ()).throw(ProcessLookupError()))
    owned = browser_chrome.ChromeProcess(_Gone(), 0, 0, None, None)  # type: ignore[arg-type]
    owned.keeper = _Keeper()  # type: ignore[assignment]
    await owned.close()
    assert stopped == [True] and owned.keeper is None
