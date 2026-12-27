"""The page resolver and the capture's page watch read the browser's pages through one reader (#3307)."""
from __future__ import annotations

import asyncio
import json
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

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


def _agent_browser(endpoint: str, *answers: str | None, before=lambda: None):
    """agent-browser's answers: the browser it drives, and which document its active page shows each time it is asked."""
    left = list(answers)

    async def run(args, _timeout):
        if tuple(args) == ("get", "cdp-url"):
            return CommandResult(0, json.dumps({"data": {"cdpUrl": endpoint}}), "")
        assert tuple(args) == ("eval", browser_cdp_targets.WHICH_DOCUMENT)
        await asyncio.sleep(0.05)  # the tabs answer meanwhile
        before()
        said = left.pop(0) if len(left) > 1 else left[0]
        return CommandResult(1 if said is None else 0, json.dumps({"data": {"result": said}}), "")

    return run


@pytest.fixture
def pages(monkeypatch):
    """Stand-in pages by target name: which document each one shows, or what it does when asked."""
    shows: dict[str, object] = {}

    class Page:
        connected: list[str] = []
        closing: dict[str, float] = {}  # how long a page's connection takes to close

        def __init__(self, endpoint):
            self.name = endpoint.rsplit("/", 1)[-1]

        async def __aenter__(self):
            await asyncio.sleep(0.1)  # longer than agent-browser takes: it is asked only once every tab has been
            if shows.get(self.name) == "can't be connected to":
                raise OSError("gone")
            self.connected.append(self.name)
            return self

        async def __aexit__(self, *_args):
            try:
                if self.name in self.closing:
                    await asyncio.sleep(self.closing[self.name])
            finally:
                self.connected.remove(self.name)

        async def call(self, method, **params):
            assert (method, params) == ("Runtime.evaluate", {"expression": browser_cdp_targets.WHICH_DOCUMENT})
            said = shows.get(self.name)
            if said == "never answers":
                await asyncio.Event().wait()
            if isinstance(said, Exception):
                raise said
            if isinstance(said, dict):
                return said
            return {"result": {"value": said}}

    monkeypatch.setattr(browser_cdp, "CdpClient", Page)
    return shows


def _tabs(monkeypatch, **tabs):
    monkeypatch.setattr(browser_cdp, "page_targets", lambda _endpoint: [
        {"url": url, "title": "Same", "webSocketDebuggerUrl": f"ws://127.0.0.1/devtools/page/{name}"} for name, url in tabs.items()])


async def _resolve(*said, before=lambda: None):
    async with asyncio.timeout(5):  # in the caller's own task, so nothing the lookup leaves behind can end unseen
        return await browser_cdp.page_endpoint(_agent_browser("ws://127.0.0.1/devtools/browser/b-1", *said, before=before))


@pytest.mark.asyncio
@pytest.mark.parametrize("other", ["https://one.test 2.5", "never answers", OSError("closed"), "can't be connected to"],
                         ids=["answers", "never-answers", "closed", "gone"])
@pytest.mark.parametrize("address", ["https://one.test/", "https://someone@one.test/", "about:blank"])
async def test_the_sessions_page_is_the_tab_that_shows_its_document_whatever_address_is_listed(monkeypatch, pages, address, other):
    _tabs(monkeypatch, other="https://one.test/", own=address, last="https://one.test/")
    pages.update(other=other, own="https://one.test 1.5", last=other)
    assert await _resolve("https://one.test 1.5") == "ws://127.0.0.1/devtools/page/own"


@pytest.mark.asyncio
@pytest.mark.parametrize("said", ["https://one.test 1.5", "https://one.test 9.5"], ids=["changes-after", "changes-before"])
async def test_a_page_that_changes_documents_while_it_is_looked_for_is_still_the_sessions_page(monkeypatch, pages, said):
    _tabs(monkeypatch, other="https://one.test/", own="https://one.test/")
    pages.update(other="https://one.test 2.5", own="https://one.test 1.5")
    found = await _resolve(said, before=lambda: pages.update(own="https://one.test 9.5"))
    assert found == "ws://127.0.0.1/devtools/page/own"


@pytest.mark.asyncio
async def test_a_page_that_changes_documents_in_both_rounds_is_still_the_sessions_page(monkeypatch, pages):
    _tabs(monkeypatch, other="https://one.test/", own="https://one.test/")
    pages.update(other="https://one.test 2.5", own="https://one.test 1.5")
    documents = iter(["https://one.test 8.5", "https://one.test 9.5"])
    found = await _resolve("https://one.test 8.5", "https://one.test 9.5", before=lambda: pages.update(own=next(documents)))
    assert found == "ws://127.0.0.1/devtools/page/own"


@pytest.mark.asyncio
async def test_a_question_lost_to_a_page_changing_documents_is_answered_by_the_next(monkeypatch, pages):
    _tabs(monkeypatch, other="https://one.test/", own="https://one.test/")
    pages.update(other="https://one.test 2.5", own="https://one.test 1.5")
    assert await _resolve(None, "https://one.test 1.5") == "ws://127.0.0.1/devtools/page/own"


@pytest.mark.asyncio
@pytest.mark.parametrize("last", [None, "never answers"], ids=["last-unread", "last-never-answers"])
@pytest.mark.parametrize("said", ["https://one.test 1.5", None], ids=["no-tab-says-so", "unread"])
async def test_another_tab_is_never_returned_for_a_page_that_cannot_be_named(monkeypatch, pages, caplog, said, last):
    _tabs(monkeypatch, other="https://one.test/", last="https://two.test/")
    pages.update(other="https://one.test 2.5", last=last)
    with pytest.raises(BrowserSessionError, match="This page couldn't be checked"):
        await _resolve(said)
    assert browser_cdp.CdpClient.connected == []
    assert caplog.messages == [f"browser page lookup refused: 0 of 2 tabs matched, {int(said is not None)} answers from agent-browser"]


@pytest.mark.asyncio
async def test_two_tabs_that_give_the_same_answer_are_refused(monkeypatch, pages, caplog):
    _tabs(monkeypatch, other="https://one.test/", own="https://one.test/")
    pages.update(other="https://one.test 1.5", own="https://one.test 1.5")
    with pytest.raises(BrowserSessionError, match="This page couldn't be checked"):
        await _resolve("https://one.test 1.5")
    assert caplog.messages == ["browser page lookup refused: 2 of 2 tabs matched, 1 answers from agent-browser"]
    # One of the two that can't be read the second time doesn't leave the other as the only match.
    with pytest.raises(BrowserSessionError, match="This page couldn't be checked"):
        await _resolve("https://one.test 1.5", before=lambda: pages.update(own=None))


@pytest.mark.asyncio
async def test_what_a_page_throws_is_not_its_answer(monkeypatch, pages):
    _tabs(monkeypatch, other="https://two.test/", own="https://one.test/")
    pages.update(other={"result": {"value": "https://one.test 1.5"}, "exceptionDetails": {"text": "Uncaught"}}, own="https://one.test 1.5")
    assert await _resolve("https://one.test 1.5") == "ws://127.0.0.1/devtools/page/own"
    pages.update(own="never answers")
    with pytest.raises(BrowserSessionError, match="This page couldn't be checked"):
        await _resolve("https://one.test 1.5")


@pytest.mark.asyncio
async def test_an_answer_counts_before_its_connection_has_closed(monkeypatch, pages):
    monkeypatch.setattr(browser_cdp.CdpClient, "closing", {"own": 1.0})
    _tabs(monkeypatch, other="https://one.test/", own="https://one.test/")
    pages.update(other="https://one.test 2.5", own="https://one.test 1.5")
    assert await _resolve("https://one.test 1.5") == "ws://127.0.0.1/devtools/page/own"
    pages.update(other="https://one.test 1.5")
    with pytest.raises(BrowserSessionError, match="This page couldn't be checked"):
        await _resolve("https://one.test 1.5")


@pytest.mark.asyncio
async def test_the_lookup_ends_every_connection_it_made(monkeypatch, pages):
    _tabs(monkeypatch, own="https://one.test/", stuck="https://two.test/")
    pages.update(own="https://one.test 1.5", stuck="never answers")
    held = []
    await _resolve("https://one.test 1.5", before=lambda: held.extend(browser_cdp.CdpClient.connected))
    assert held == ["stuck"] and browser_cdp.CdpClient.connected == []
    asking = asyncio.Event()
    lookup = asyncio.create_task(_resolve("https://one.test 8.5", before=asking.set))
    await asking.wait()
    lookup.cancel()
    await asyncio.gather(lookup, return_exceptions=True)
    assert browser_cdp.CdpClient.connected == []


@pytest.mark.asyncio
async def test_the_resolver_and_the_watch_see_the_same_pages(browser, pages):
    pages.update({"tab-2": "https://two.test 1.5"})
    listed = browser_cdp_targets.page_targets(browser)
    assert [page["id"] for page in listed] == ["tab-1", "tab-2", "tab-3", "tab-4"]
    assert page_watch._page_ids(browser, 3) == frozenset({"tab-1", "tab-2", "tab-3", "tab-4"})
    by_endpoint = {page["webSocketDebuggerUrl"]: page["id"] for page in listed}
    assert by_endpoint[await browser_cdp.page_endpoint(_agent_browser(browser, "https://two.test 1.5"))] == "tab-2"


@pytest.mark.asyncio
async def test_a_bad_listing_is_refused_for_both(bad_browser):
    with pytest.raises(BrowserSessionError, match=browser_cdp_targets.PAGES_UNREADABLE):
        await browser_cdp.page_endpoint(_agent_browser(bad_browser, "https://one.test/"))
    # The watch treats any raise from its page read as "every document is marked" (rule 7 tests).
    with pytest.raises(BrowserSessionError):
        page_watch._page_ids(bad_browser, 3)


@pytest.mark.asyncio
async def test_an_unreachable_browser_is_refused_for_both():
    server = ThreadingHTTPServer(("127.0.0.1", 0), BaseHTTPRequestHandler)  # bound, then closed: nothing listens
    endpoint = f"ws://127.0.0.1:{server.server_address[1]}/devtools/browser/gone"
    server.server_close()
    with pytest.raises(BrowserSessionError):
        await browser_cdp.page_endpoint(_agent_browser(endpoint, "https://one.test/"))
    with pytest.raises(BrowserSessionError):
        page_watch._page_ids(endpoint, 1)
