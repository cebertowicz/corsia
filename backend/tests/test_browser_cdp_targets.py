"""The page resolver and the capture's page watch read the browser's pages through one reader (#3307)."""
from __future__ import annotations

import asyncio
import json
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
import websockets

from host_access import browser_cdp, browser_cdp_targets, browser_page_watch as page_watch
from host_access.browser_cli import CommandResult
from host_access.browser_session_state import BrowserSessionError

LISTING = [
    {"id": "tab-1", "type": "page", "url": "https://one.test/", "title": "One",
     "webSocketDebuggerUrl": "ws://127.0.0.1/devtools/page/tab-1"},
    {"id": "frame-1", "type": "iframe", "url": "https://frame.test/", "webSocketDebuggerUrl": "ws://127.0.0.1/f"},
    {"id": "worker-1", "type": "service_worker", "webSocketDebuggerUrl": "ws://127.0.0.1/w"},
    "not a target",
    {"id": "settings", "type": "page", "url": browser_cdp_targets.SETTINGS_PAGE, "title": "Settings",
     "webSocketDebuggerUrl": "ws://127.0.0.1/devtools/page/settings"},  # the page a site clear reads is nobody's tab
    {"id": "tab-2", "type": "page", "url": "https://two.test/", "title": "Two",
     "webSocketDebuggerUrl": "ws://127.0.0.1/devtools/page/tab-2"},
    # Settings a person opened are a tab like any other.
    {"id": "tab-3", "type": "page", "url": "chrome://settings/content", "title": "Settings",
     "webSocketDebuggerUrl": "ws://127.0.0.1/devtools/page/tab-3"},
    {"id": "tab-4", "type": "page", "url": "chrome://settings/content/siteDetails?site=https%3A%2F%2Fone.test", "title": "Settings",
     "webSocketDebuggerUrl": "ws://127.0.0.1/devtools/page/tab-4"},
]


def _serve(body: bytes) -> Iterator[str]:
    class Listing(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802 - http.server's handler name
            self.send_response(200 if self.path == "/json/list" else 404)
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args: object) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Listing)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"ws://127.0.0.1:{server.server_address[1]}/devtools/browser/b-1"
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


@pytest.fixture
def browser() -> Iterator[str]:
    yield from _serve(json.dumps(LISTING).encode())


@pytest.fixture(params=[b'{"not": "a list"}', b"not json"], ids=["not-a-list", "not-json"])
def bad_browser(request: pytest.FixtureRequest) -> Iterator[str]:
    yield from _serve(request.param)


def _agent_browser(endpoint: str, pages: dict[str, object], *own: str, before=lambda: None, asked=None):
    """agent-browser: the browser it drives, and a script it runs in the tabs called ``own``, its active page being one of them."""
    async def run(args, _timeout):
        if tuple(args) == ("get", "cdp-url"):
            return CommandResult(0, json.dumps({"data": {"cdpUrl": endpoint}}), "")
        [verb, script] = args
        assert verb == "eval" and script.startswith("0 //# sourceURL=")  # it does nothing in the page
        name = script.partition("=")[2]
        if asked is not None:
            asked.append(name)
        before()
        for page in browser_cdp.CdpClient.connected:
            if page.name in own:
                page.runs(name)
        return CommandResult(0, json.dumps({"data": {"result": 0}}), "")

    return run


@pytest.fixture
def pages(monkeypatch):
    """Stand-in tabs by name: what is wrong with each one, if anything. As in Chrome, a tab reports a script it runs only to a
    connection that has asked by then, and Chrome answers for a tab whose page is stuck."""
    faults: dict[str, object] = {}

    class Page:
        connected: list["Page"] = []
        sent: list[tuple[str, str]] = []
        limits: list[tuple[int | None, float | None]] = []

        def __init__(self, endpoint, *, max_size=2**20, open_timeout=3):
            self.name = endpoint.rsplit("/", 1)[-1]
            self.limits.append((max_size, open_timeout))
            self.socket = self
            self.said: asyncio.Queue[object] = asyncio.Queue()
            self.asked = 0
            self.reports = False

        async def __aenter__(self):
            await asyncio.sleep(0.1)  # longer than agent-browser takes: it must be asked only once every tab is listening
            if faults.get(self.name) == "can't be connected to":
                raise OSError("gone")
            self.connected.append(self)
            return self

        async def __aexit__(self, *_args):
            self.connected.remove(self)

        def next_request(self):
            return self.asked + 1

        async def send(self, method, **_params):
            self.asked += 1
            self.sent.append((self.name, method))
            if faults.get(self.name) == "closes as it is asked":
                raise websockets.ConnectionClosedError(None, None)
            fault = faults.get(self.name)
            if fault == "never answers" or fault == "stops answering" and self.asked > 3:
                return self.asked
            if fault == "slow to listen":  # Chrome takes what this connection sent only later
                asyncio.get_running_loop().call_later(0.2, self.takes, method, self.asked)
            else:
                self.takes(method, self.asked)
            return self.asked

        def takes(self, method, request):
            if method == "Debugger.enable":
                self.reports = True
                for url in ("", "corsia-", "https://one.test/app.js"):  # the page's own scripts
                    self.said.put_nowait({"method": "Debugger.scriptParsed", "params": {"url": url}})
            self.said.put_nowait({"id": request, "result": {}})

        async def call(self, method):
            request = await self.send(method)
            while json.loads(await self.recv()).get("id") != request:
                pass

        def runs(self, name):
            if self.reports:
                self.said.put_nowait({"method": "Debugger.scriptParsed", "params": {"url": name}})
            if faults.get(self.name) == "closes after it ran":
                self.said.put_nowait(websockets.ConnectionClosedError(None, None))

        async def recv(self):
            said = await self.said.get()
            if isinstance(said, Exception):
                raise said
            return json.dumps(said)

    monkeypatch.setattr(browser_cdp, "CdpClient", Page)
    return faults


def _tabs(monkeypatch, *tabs):
    monkeypatch.setattr(browser_cdp, "page_targets", lambda _endpoint: [
        {"url": "https://one.test/", "title": "Same", "webSocketDebuggerUrl": f"ws://127.0.0.1/devtools/page/{name}"} for name in tabs])


async def _resolve(pages, *own, **kwargs):
    async with asyncio.timeout(5):  # in the caller's own task, so nothing the lookup leaves behind can end unseen
        return await browser_cdp.page_endpoint(_agent_browser("ws://127.0.0.1/devtools/browser/b-1", pages, *own, **kwargs))


@pytest.mark.asyncio
@pytest.mark.parametrize("fault", [None, "can't be connected to", "closes as it is asked"], ids=["well", "gone", "closes"])
async def test_the_sessions_page_is_the_tab_that_ran_agent_browsers_script(monkeypatch, pages, fault):
    _tabs(monkeypatch, "first", "own", "last")
    pages.update(first=fault, last=fault)
    assert await _resolve(pages, "own") == "ws://127.0.0.1/devtools/page/own"
    assert browser_cdp.CdpClient.connected == []


@pytest.mark.asyncio
@pytest.mark.parametrize("fault", [None, "can't be connected to", "closes as it is asked", "closes after it ran"],
                         ids=["did-not-run-it", "gone", "closes", "closes-after"])
async def test_a_tab_is_never_named_because_the_others_are_ruled_out(monkeypatch, pages, caplog, fault):
    _tabs(monkeypatch, "other", "own")
    pages.update(own=fault)
    asked = []
    with pytest.raises(BrowserSessionError, match="^This page couldn't be checked$"):
        await _resolve(pages, *(["own"] if fault else []), asked=asked)
    assert caplog.messages == ["browser page lookup refused: 0 of 2 tabs ran agent-browser's script"]
    assert len(asked) == 1 and browser_cdp.CdpClient.connected == []


@pytest.mark.asyncio
async def test_two_tabs_that_ran_the_script_are_refused(monkeypatch, pages, caplog):
    _tabs(monkeypatch, "other", "own")
    with pytest.raises(BrowserSessionError, match="This page couldn't be checked"):
        await _resolve(pages, "other", "own")
    assert caplog.messages == ["browser page lookup refused: 2 of 2 tabs ran agent-browser's script"]


@pytest.mark.asyncio
async def test_each_lookup_uses_a_name_of_its_own(monkeypatch, pages):
    _tabs(monkeypatch, "other", "own")
    asked = []
    for _ in range(3):
        await _resolve(pages, "own", asked=asked)
    assert len(set(asked)) == 3 and all(len(name) > 32 for name in asked)


@pytest.mark.asyncio
async def test_listening_never_stops_a_page_at_its_own_breakpoint(monkeypatch, pages):
    _tabs(monkeypatch, "own", "other")
    await _resolve(pages, "own")
    sent = [method for name, method in browser_cdp.CdpClient.sent if name == "own"]
    assert sent.index("Debugger.setSkipAllPauses") < sent.index("Debugger.enable")


@pytest.mark.asyncio
async def test_a_tab_is_listened_to_with_no_limit_on_connecting_or_on_a_message(monkeypatch, pages):
    _tabs(monkeypatch, "own", "other")
    await _resolve(pages, "own")
    assert browser_cdp.CdpClient.limits == [(None, None)] * 2


@pytest.mark.asyncio
async def test_the_script_runs_only_once_chrome_has_taken_the_request_to_listen(monkeypatch, pages):
    _tabs(monkeypatch, "other", "own")
    pages.update(own="slow to listen")
    assert await _resolve(pages, "own") == "ws://127.0.0.1/devtools/page/own"


@pytest.mark.asyncio
@pytest.mark.parametrize("fault", ["never answers", "stops answering"])
async def test_a_tab_that_never_answers_ends_the_wait_at_the_lookups_own_limit(monkeypatch, pages, fault):
    monkeypatch.setattr(browser_cdp, "PAGE_QUESTION_TIMEOUT", 0.5, raising=False)
    _tabs(monkeypatch, "other", "own")
    pages.update(own=fault)
    with pytest.raises(BrowserSessionError, match="^This page couldn't be checked$"):
        await _resolve(pages)
    assert browser_cdp.CdpClient.connected == []


@pytest.mark.asyncio
@pytest.mark.parametrize("fault", ["never answers", "stops answering"])
async def test_another_tab_that_gives_no_answer_does_not_hide_the_one_that_ran_it(monkeypatch, pages, fault):
    monkeypatch.setattr(browser_cdp, "PAGE_QUESTION_TIMEOUT", 1, raising=False)
    _tabs(monkeypatch, "other", "own")
    pages.update(other=fault, own="slow to listen")
    assert await _resolve(pages, "own") == "ws://127.0.0.1/devtools/page/own"
    assert browser_cdp.CdpClient.connected == []


@pytest.mark.asyncio
@pytest.mark.parametrize("turn", [0.5, 2.5])
async def test_the_scripts_turn_behind_another_command_is_not_counted(monkeypatch, pages, turn):
    monkeypatch.setattr(browser_cdp, "PAGE_QUESTION_TIMEOUT", 1, raising=False)
    _tabs(monkeypatch, "other", "own")
    pages.update(own="slow to listen")
    ask = _agent_browser("ws://127.0.0.1/devtools/browser/b-1", pages, "own")

    async def run(args, timeout):  # a command waits its turn first, and only then does its own limit start
        if args[0] == "eval":
            await asyncio.sleep(turn)
        return await ask(args, timeout)

    async with asyncio.timeout(5):
        assert await browser_cdp.page_endpoint(run) == "ws://127.0.0.1/devtools/page/own"


@pytest.mark.asyncio
async def test_the_lookup_ends_every_connection_it_made(monkeypatch, pages):
    _tabs(monkeypatch, "other", "own")
    asking = asyncio.Event()

    async def waits(args, _timeout):
        if tuple(args) == ("get", "cdp-url"):
            return CommandResult(0, json.dumps({"data": {"cdpUrl": "ws://127.0.0.1/devtools/browser/b-1"}}), "")
        asking.set()
        await asyncio.Event().wait()

    lookup = asyncio.create_task(browser_cdp.page_endpoint(waits))
    await asyncio.wait_for(asking.wait(), 5)
    assert len(browser_cdp.CdpClient.connected) == 2
    lookup.cancel()
    await asyncio.gather(lookup, return_exceptions=True)
    assert browser_cdp.CdpClient.connected == []


@pytest.mark.asyncio
async def test_the_resolver_and_the_watch_see_the_same_pages(browser, pages):
    listed = browser_cdp_targets.page_targets(browser)
    assert [page["id"] for page in listed] == ["tab-1", "tab-2", "tab-3", "tab-4"]
    assert page_watch._page_ids(browser, 3) == frozenset({"tab-1", "tab-2", "tab-3", "tab-4"})
    by_endpoint = {page["webSocketDebuggerUrl"]: page["id"] for page in listed}
    assert by_endpoint[await browser_cdp.page_endpoint(_agent_browser(browser, pages, "tab-2"))] == "tab-2"


@pytest.mark.asyncio
async def test_a_bad_listing_is_refused_for_both(bad_browser):
    with pytest.raises(BrowserSessionError, match=browser_cdp_targets.PAGES_UNREADABLE):
        await browser_cdp.page_endpoint(_agent_browser(bad_browser, {}))
    # The watch treats any raise from its page read as "every document is marked" (rule 7 tests).
    with pytest.raises(BrowserSessionError):
        page_watch._page_ids(bad_browser, 3)


@pytest.mark.asyncio
async def test_an_unreachable_browser_is_refused_for_both():
    server = ThreadingHTTPServer(("127.0.0.1", 0), BaseHTTPRequestHandler)  # bound, then closed: nothing listens
    endpoint = f"ws://127.0.0.1:{server.server_address[1]}/devtools/browser/gone"
    server.server_close()
    with pytest.raises(BrowserSessionError):
        await browser_cdp.page_endpoint(_agent_browser(endpoint, {}))
    with pytest.raises(BrowserSessionError):
        page_watch._page_ids(endpoint, 1)
