"""The saved-login fill's marks with the real page watch (browser_fill_marks.agent_command over PageWatch).

A script command's page watch must see every document the page showed while the command ran, so a history restore of
the first document (which comes back under its own loader id) can't hide a document committed in between (#3361).
"""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest
from loguru import logger

from host_access import browser_cdp, browser_fill_marks as marks, browser_login_capture as capture, browser_page_watch as watch_module, browser_login_fill
from host_access.browser_cli import CommandResult
from host_access.browser_session_state import BrowserSessionError

THREAD = "thread-marks-watch"


@pytest.fixture(autouse=True)
def _fresh():
    marks.forget(THREAD)
    yield
    marks.forget(THREAD)


async def on_example(args, _timeout):
    """agent-browser, asked which page it is on: the one the marks read."""
    assert args == ("get", "url")
    return CommandResult(0, json.dumps({"success": True, "data": {"url": "https://www.example.com/page"}}), "")


class Tab:
    """One page target: its main document, the browser's page targets, and the watch sockets on it."""

    def __init__(self) -> None:
        self.loader, self.pages = "L1", {"page-1"}
        self.queues: list[asyncio.Queue] = []

    def client(self, _endpoint: str) -> TabClient:
        return TabClient(self)

    def navigate(self, loader: str) -> None:
        """A main-frame commit, or a back/forward cache restore, which brings a document back under its own loader."""
        self.loader = loader
        for queue in self.queues:
            queue.put_nowait({"method": "Page.frameNavigated", "params": {"frame": {"id": "top", "loaderId": loader}}})


class TabClient:
    """A CDP connection to the tab, as the page watch uses it: calls, and a socket it alone reads once started."""

    def __init__(self, tab: Tab) -> None:
        self.tab, self.sent, self.socket = tab, 0, self
        self.queue: asyncio.Queue = asyncio.Queue()

    async def __aenter__(self) -> TabClient:
        return self

    async def __aexit__(self, *_args) -> None:
        if self.queue in self.tab.queues:
            self.tab.queues.remove(self.queue)

    async def recv(self) -> str:
        return json.dumps(await self.queue.get())

    def next_request(self) -> int:
        return self.sent + 1

    async def send(self, method: str) -> int:
        self.sent += 1
        self.queue.put_nowait({"id": self.sent, "result": await self.call(method)})
        return self.sent

    async def call(self, method: str) -> dict:
        if method == "Page.enable":
            self.tab.queues.append(self.queue)
            return {}
        assert method == "Page.getFrameTree"
        return {"frameTree": {"frame": {"id": "top", "loaderId": self.tab.loader}}}


@pytest.fixture
def tab(monkeypatch) -> Tab:
    tab = Tab()

    async def page(_endpoint):
        return tab.loader, "example.com"

    monkeypatch.setattr(marks, "_page", page)
    monkeypatch.setattr(watch_module, "CdpClient", tab.client)
    monkeypatch.setattr(watch_module, "_page_ids", lambda _endpoint, _timeout: frozenset(tab.pages))
    return tab


async def _refused(document: str, site: str) -> bool:
    # A marked session refuses before the fill opens any connection of its own.
    return not await browser_login_fill.clean_page(THREAD, "s1", document, site, "ws://browser", "ws://page")


@pytest.mark.asyncio
async def test_a_history_restore_cant_hide_the_document_a_script_ran_in(tab):
    # The script runs in a second document on another site; history then restores the first from the back/forward
    # cache under its own loader, before the command ends and the page is read again.
    async with marks.agent_command(THREAD, "s1", "ws://page", ("eval", "1"), run=on_example) as finished:
        tab.navigate("L2")
        tab.navigate("L1")
        finished(True)
    assert tab.loader == "L1" and marks.session_marked(THREAD, "s1")
    assert await _refused("L2", "other.test")
    assert not tab.queues  # the watch's connection is closed


@pytest.mark.asyncio
async def test_a_script_that_stayed_in_its_document_leaves_the_session_unmarked(tab):
    async with marks.agent_command(THREAD, "s1", "ws://page", ("wait", "--fn", "window.ready"), run=on_example) as finished:
        finished(True)
    assert not marks.session_marked(THREAD, "s1") and marks.scripted(THREAD, "L1")
    assert not marks.scripted(THREAD, "L2") and not marks.site_marked(THREAD, "s1", "other.test")
    assert await _refused("L1", "example.com")
    assert not tab.queues


@pytest.mark.asyncio
async def test_a_page_that_opened_during_a_script_marks_the_session(tab):
    async with marks.agent_command(THREAD, "s1", "ws://page", ("eval", "1"), run=on_example) as finished:
        tab.pages.add("page-2")
        finished(True)
    assert marks.session_marked(THREAD, "s1")


@pytest.mark.asyncio
async def test_a_watch_that_cant_connect_marks_the_session(tab, monkeypatch):
    class Unreachable:
        def __init__(self, _endpoint):
            pass

        async def __aenter__(self):
            raise OSError("refused")

    monkeypatch.setattr(watch_module, "CdpClient", Unreachable)
    async with marks.agent_command(THREAD, "s1", "ws://page", ("eval", "1"), run=on_example) as finished:
        finished(True)
    assert marks.session_marked(THREAD, "s1")


@pytest.mark.asyncio
async def test_a_cancelled_watch_start_marks_the_session_and_cancels(tab, monkeypatch):
    class Stalled:
        def __init__(self, _endpoint):
            pass

        async def __aenter__(self):
            raise asyncio.CancelledError

    monkeypatch.setattr(watch_module, "CdpClient", Stalled)
    with pytest.raises(asyncio.CancelledError):
        async with marks.agent_command(THREAD, "s1", "ws://page", ("eval", "1"), run=on_example):
            pytest.fail("the command must not run once its watch was cancelled")
    assert marks.session_marked(THREAD, "s1")


def answer(address: str | None, returncode: int = 0) -> CommandResult:
    """agent-browser's answer to a script: it names an address, or none."""
    data = {"result": "ok"} if address is None else {"origin": address, "result": "ok"}
    return CommandResult(returncode, json.dumps({"success": not returncode, "data": data}), "")


def on_page_of(address: str | Exception):
    async def run(args, _timeout):
        assert args == ("get", "url")
        if isinstance(address, Exception):
            raise address
        return CommandResult(0, json.dumps({"success": True, "data": {"url": address}}), "")
    return run


EVAL, FAILED_EVAL = answer("https://other.test/popup"), CommandResult(1, '{"success":false,"data":null,"error":"x"}', "")


@pytest.mark.asyncio
@pytest.mark.parametrize("closes", [False, True], ids=["it stays open", "it closes before the command ends"])
async def test_a_page_that_opened_between_the_pick_and_the_watch_marks_the_session(tab, closes):
    # The answer names the picked page's site, so only the list from before the pick tells.
    before = frozenset(tab.pages)
    tab.pages.add("page-2")
    async with marks.agent_command(THREAD, "s1", "ws://browser/devtools/page/page-1", ("eval", "1"), run=on_example, before=before) as finished:
        if closes:
            tab.pages.discard("page-2")
        finished(True, answer("https://example.com/next"))
    assert marks.session_marked(THREAD, "s1")
    assert await _refused("L9", "other.test")


@pytest.mark.asyncio
@pytest.mark.parametrize(("result", "now_on"), [
    (EVAL, "https://example.com/page"),
    (FAILED_EVAL, "https://other.test/popup"),
    (answer(None), "https://other.test/popup"),
    (answer(None), BrowserSessionError("The browser is busy")),
    (answer(None), OSError("too many open files")),
    (answer(None), RuntimeError("anything else")),
    (answer(None), "about:blank"),
], ids=["the answer names it", "the script failed there", "the answer names no page", "the browser refuses", "nothing can be asked",
        "asking fails some other way", "a page with no site"])
async def test_a_script_that_ran_on_a_page_of_another_site_marks_the_session(tab, result, now_on):
    # The other page was open before the pick, so neither list shows a new one.
    tab.pages.add("page-2")
    async with marks.agent_command(THREAD, "s1", "ws://browser/devtools/page/page-1", ("eval", "1"),
                                   run=on_page_of(now_on), before=frozenset(tab.pages)) as finished:
        finished(True, result)
    assert marks.session_marked(THREAD, "s1")
    assert await _refused("L9", "other.test")


@pytest.mark.asyncio
@pytest.mark.parametrize("result", [answer("https://login.example.com/a"), FAILED_EVAL, answer(None)],
                         ids=["named", "failed", "names no page"])
async def test_another_tab_open_all_along_marks_nothing_but_the_page_the_script_ran_on(tab, result):
    tab.pages.add("page-2")
    async with marks.agent_command(THREAD, "s1", "ws://browser/devtools/page/page-1", ("eval", "1"),
                                   run=on_example, before=frozenset(tab.pages)) as finished:
        finished(True, result)
    assert not marks.session_marked(THREAD, "s1") and marks.site_marked(THREAD, "s1", "example.com")
    assert not marks.site_marked(THREAD, "s1", "other.test")


@pytest.mark.asyncio
@pytest.mark.parametrize(("result", "marked"), [(answer("https://example.com/"), False), (FAILED_EVAL, True), (answer(None), True)],
                         ids=["named", "failed", "names no page"])
async def test_a_tab_that_closed_during_a_script_marks_the_session_unless_the_answer_names_the_page(tab, result, marked):
    tab.pages.add("page-2")
    async with marks.agent_command(THREAD, "s1", "ws://browser/devtools/page/page-1", ("eval", "1"),
                                   run=on_example, before=frozenset(tab.pages)) as finished:
        tab.pages.discard("page-2")
        finished(True, result)
    assert marks.session_marked(THREAD, "s1") is marked


@pytest.mark.asyncio
@pytest.mark.parametrize("result", [FAILED_EVAL, answer(None)], ids=["failed", "names no page"])
async def test_a_tab_that_closes_as_the_page_is_asked_for_marks_the_session(tab, result):
    async def closes(args, timeout):
        tab.pages.discard("page-2")
        return await on_example(args, timeout)
    tab.pages.add("page-2")
    async with marks.agent_command(THREAD, "s1", "ws://browser/devtools/page/page-1", ("eval", "1"),
                                   run=closes, before=frozenset(tab.pages)) as finished:
        finished(True, result)
    assert marks.session_marked(THREAD, "s1")
    assert not tab.queues


@pytest.mark.asyncio
async def test_a_command_cancelled_after_its_script_finished_marks_the_session_and_asks_nothing(tab):
    async def never(_args, _timeout):
        pytest.fail("a cancelled command asks agent-browser nothing more")
    with pytest.raises(asyncio.CancelledError):
        async with marks.agent_command(THREAD, "s1", "ws://page", ("eval", "1"), run=never, before=frozenset(tab.pages)) as finished:
            finished(True, answer(None))
            raise asyncio.CancelledError
    assert marks.session_marked(THREAD, "s1")


@pytest.mark.asyncio
async def test_a_browser_that_ended_before_the_list_is_named_as_the_command_would_name_it():
    async def ended(args, _timeout):
        assert args == ("get", "cdp-url")
        raise BrowserSessionError("the browser stopped responding")
    runtime = SimpleNamespace(chrome=None, record=SimpleNamespace(binding=object()))
    with pytest.raises(BrowserSessionError, match="the browser stopped responding"):
        await capture.pages_before(runtime, ended, ("eval", "1"))


@pytest.mark.asyncio
async def test_a_new_page_the_command_itself_picked_marks_only_that_page(tab):
    # It opened after the list and before the pick, and agent-browser was already on it: the script's page is known.
    tab.pages.add("page-2")
    async with marks.agent_command(THREAD, "s1", "ws://browser/devtools/page/page-2", ("eval", "1"),
                                   run=on_example, before=frozenset({"page-1"})) as finished:
        finished(True, answer("https://example.com/popup"))
    assert not marks.session_marked(THREAD, "s1")


@pytest.mark.asyncio
async def test_a_cancel_while_the_page_is_asked_for_marks_the_session(tab):
    async def cancelled(_args, _timeout):
        raise asyncio.CancelledError
    with pytest.raises(asyncio.CancelledError):
        async with marks.agent_command(THREAD, "s1", "ws://page", ("eval", "1"), run=cancelled) as finished:
            finished(True, FAILED_EVAL)
    assert marks.session_marked(THREAD, "s1")


@pytest.mark.asyncio
@pytest.mark.parametrize("own_chrome", [True, False], ids=["CORSIA started Chrome", "agent-browser started it"])
async def test_the_pages_before_a_pick_come_from_the_running_browser(monkeypatch, own_chrome):
    asked, listed = [], []

    async def run(args, _timeout):
        asked.append(args)
        return CommandResult(0, json.dumps({"success": True, "data": {"cdpUrl": "ws://asked"}}), "")

    def pages(endpoint, _timeout):
        listed.append(endpoint)
        return frozenset({"page-1"})

    monkeypatch.setattr(watch_module, "_page_ids", pages)
    chrome = SimpleNamespace(endpoint="ws://own") if own_chrome else None
    runtime = SimpleNamespace(chrome=chrome, record=SimpleNamespace(binding=object()))
    assert await capture.pages_before(runtime, run, ("eval", "1")) == {"page-1"}
    assert await capture.pages_before(runtime, run, ("fill", "@e1", "x")) == {"page-1"}
    assert listed == (["ws://own"] * 2 if own_chrome else ["ws://asked"] * 2)
    assert asked == ([] if own_chrome else [("get", "cdp-url")] * 2)
    assert await capture.pages_before(runtime, run, ("snapshot", "-i")) is None  # neither watch follows it
    runtime.record.binding = None
    assert await capture.pages_before(runtime, run, ("eval", "1")) == frozenset()  # no browser yet, so no page
    assert len(listed) == 2


@pytest.mark.asyncio
async def test_a_page_list_that_cant_be_read_counts_every_other_page_as_new(tab, monkeypatch):
    def unreadable(_endpoint, _timeout):
        raise BrowserSessionError("This page couldn't be checked")
    listed = watch_module._page_ids
    monkeypatch.setattr(watch_module, "_page_ids", unreadable)
    runtime = SimpleNamespace(chrome=SimpleNamespace(endpoint="ws://own"), record=SimpleNamespace(binding=object()))
    before = await capture.pages_before(runtime, on_example, ("eval", "1"))
    monkeypatch.setattr(watch_module, "_page_ids", listed)
    for pages, marked in (({"page-1"}, False), ({"page-1", "page-2"}, True)):
        tab.pages = pages
        async with marks.agent_command(THREAD, "s1", "ws://browser/devtools/page/page-1", ("eval", "1"), run=on_example, before=before) as finished:
            finished(True, answer("https://example.com/"))
        assert marks.session_marked(THREAD, "s1") is marked


@pytest.mark.asyncio
async def test_typing_after_another_page_opened_offers_no_login_typed_in_either(tab, monkeypatch):
    capture._reset_for_tests()
    tab.pages.add("page-2")
    writes = await capture.agent_writes(THREAD, "ws://browser/devtools/page/page-1", ("fill", "@e1", "x"), None, frozenset({"page-1"}))
    await writes.settle()
    assert capture._marked(THREAD, "any other document")
    capture._reset_for_tests()


ON_EXAMPLE = "https://www.example.com/page"


@pytest.mark.asyncio
@pytest.mark.parametrize(("said", "listed", "marked"), [
    (ON_EXAMPLE, ["https://other.test/", ON_EXAMPLE], False),
    (ON_EXAMPLE, ["https://other.test/", "https://www.example.com/next"], True),
    (None, ["https://other.test/", ON_EXAMPLE], True),
], ids=["a page has the address", "no page has it", "no address given"])
async def test_a_script_whose_page_wasnt_matched_by_its_address_marks_the_session_first(tab, monkeypatch, said, listed, marked):
    async def run(args, _timeout):
        data = {"cdpUrl": "ws://browser/devtools/browser/1"} if args == ("get", "cdp-url") else {args[1]: said}
        return CommandResult(0, json.dumps({"success": True, "data": data}), "")
    targets = [{"type": "page", "id": f"page-{n}", "url": url, "webSocketDebuggerUrl": f"ws://browser/devtools/page/page-{n}"}
               for n, url in enumerate(listed, 1)]
    monkeypatch.setattr(browser_cdp, "page_targets", lambda _endpoint: list(targets))
    tab.pages = {"page-1", "page-2"}
    runtime = SimpleNamespace(chrome=SimpleNamespace(endpoint="ws://browser/devtools/browser/1"), record=SimpleNamespace(binding=object()))
    before, endpoint, matched = await capture.pick_page(runtime, run, ("eval", "1"), needed=True)
    assert endpoint == f"ws://browser/devtools/page/page-{1 if marked else 2}"  # the pick doesn't depend on the mark
    logged: list[str] = []
    sink = logger.add(logged.append, level="INFO", format="{message}")
    try:
        async with marks.agent_command(THREAD, "s1", endpoint, ("eval", "1"), run=on_example, before=before, matched=matched) as finished:
            assert marks.session_marked(THREAD, "s1") is marked  # before the script runs
            finished(True, answer("https://example.com/"))
    finally:
        logger.remove(sink)
    assert marks.session_marked(THREAD, "s1") is marked
    assert marks.site_marked(THREAD, "s1", "example.com")  # the picked page's own marks are made either way
    lines = [line for line in logged if "wasn't matched" in line]
    assert len(lines) == marked and not any("example" in line or "other" in line for line in lines)


@pytest.mark.asyncio
@pytest.mark.parametrize(("args", "navigation"), [(("click", "@e1"), False), (("eval", "1"), True)], ids=["no script", "CORSIA's own open"])
async def test_a_command_that_runs_no_script_of_the_agents_marks_nothing_when_unmatched(tab, args, navigation):
    async with marks.agent_command(THREAD, "s1", "ws://page", args, run=on_example, matched=False, navigation=navigation) as finished:
        finished(True)
    assert not marks.session_marked(THREAD, "s1")
