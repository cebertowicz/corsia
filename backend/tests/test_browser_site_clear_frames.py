"""A site clear blanks the site's frames inside other sites' pages and keeps those pages open."""
import asyncio
import json

import pytest

from host_access import browser_site_clear, browser_site_frames
from host_access.browser_session_state import CdpCallError
from tests.test_browser_site_clear import FakeCdp

SITE = "https://login.example.com"
KEY = "https://login.example.com/^0https://shop.org"
EMPTY = browser_site_frames.EMPTY_PAGE


class FramedCdp(FakeCdp):
    """One page of another site, "shop", around the frames a test adds. A key that is an exception is raised."""

    def __init__(self):
        super().__init__()
        self.pages = [{"type": "page", "targetId": "shop", "url": "https://shop.org/"},
                      {"type": "page", "targetId": "other", "url": "https://other.org/"}]
        self.keys = {}
        self.inbox = asyncio.Queue()
        self.socket = self
        self.sent = []
        self.saved = set()
        self.put_back = 0  # how many times the page puts a blanked frame back
        self.stuck = set()  # frames whose old document never goes away
        self.answer = {}  # extra keys on Chrome's answer to the navigation
        self.report = "navigated"  # or "tree": the new document answers the waiting tree request instead
        self.prompts = []  # dialogs that open when a frame is sent away

    def add(self, target, url, key, parent="shop"):
        self.pages.append({"type": "iframe", "targetId": target, "url": url, "parentId": parent})
        self.keys[target] = key
        if isinstance(key, str):
            self.saved.add(key)

    def frame(self, target):
        return next(row for row in self.pages if row["targetId"] == target)

    async def call_in(self, session, method, **params):
        if method == "Storage.getStorageKeyForFrame":
            key = self.keys.get(params["frameId"]) or opaque()  # a page at about:blank no site opened has no key
            if isinstance(key, Exception):
                raise key
            return {"storageKey": key}
        if method == "Storage.clearDataForStorageKey":
            self.saved.discard(params["storageKey"])
        return await super().call_in(session, method, **params)

    async def send(self, method, *, session_id=None, **params):
        self.sent.append((method, session_id, params))
        request = len(self.sent)
        if method == "Page.navigate":
            # Chrome answers before the old document is gone; a report about another document comes along.
            await self.inbox.put({"id": request, "result": {"loaderId": "ours", **self.answer}})
            await self._navigated(session_id, "its-own-reload")
            for dialog in self.prompts:
                await self.inbox.put({"method": "Page.javascriptDialogOpening", "sessionId": "shop", "params": dialog})
        elif method == "Page.getFrameTree":
            gone = not self.prompts and session_id not in self.stuck
            if self.report == "tree" and gone:
                await self._go_blank(session_id)
                await self.inbox.put({"id": request, "result": {"frameTree": {"frame": {"id": session_id, "loaderId": "ours"}}}})
                return request
            await self.inbox.put({"id": request, "result": {"frameTree": {"frame": {"id": session_id, "loaderId": "old"}}}})
            if gone:
                await self._go_blank(session_id)
        elif method == "Page.handleJavaScriptDialog":
            await self._go_blank("f")
        return request

    async def _navigated(self, target, loader):
        await self.inbox.put({"method": "Page.frameNavigated", "sessionId": target,
                              "params": {"frame": {"id": target, "loaderId": loader}}})

    async def _go_blank(self, target):
        row = self.frame(target)
        if self.report == "navigated":
            await self._navigated(target, "ours")
        if self.put_back:
            self.put_back -= 1
            self.saved.add(KEY)
            return
        row["url"], self.keys[target] = EMPTY, opaque()

    async def recv(self):
        return json.dumps(await self.inbox.get())

    def closed(self):
        return [params["targetId"] for method, params in self.calls if method == "Target.closeTarget"]


def opaque():
    return CdpCallError("This page couldn't be checked", browser_site_frames.NO_STORAGE)


@pytest.fixture
def chrome(monkeypatch):
    fake = FramedCdp()
    monkeypatch.setattr(browser_site_clear.browser_cdp, "CdpClient", lambda *_a, **_kw: fake)
    monkeypatch.setattr(browser_site_clear.browser_cdp, "BROWSER_CALL_TIMEOUT", 0.2)
    return fake


@pytest.mark.asyncio
@pytest.mark.parametrize(("url", "key"), [
    (f"{SITE}/account", KEY),
    ("https://other.example.com/", "https://other.example.com/^0https://shop.org"),
    (f"blob:{SITE}/1b2c", KEY),
    ("about:blank", KEY),
    (f"{SITE}/in-a-data-page", "https://login.example.com/^4123^5456^6"),
    (f"{SITE}/sandboxed", opaque()),
    (f"blob:{SITE}/sandboxed", opaque()),
])
async def test_a_frame_of_the_site_goes_blank_and_its_page_stays(chrome, url, key):
    chrome.add("f", url, key)
    await browser_site_clear.clear("ws://test", SITE)
    assert chrome.frame("f")["url"] == EMPTY
    assert not chrome.saved
    assert chrome.closed() == []


@pytest.mark.asyncio
@pytest.mark.parametrize(("url", "key"), [
    ("https://ads.net/", AssertionError("a frame at another site's address is not read")),
    ("about:blank", "https://ads.net/^0https://shop.org"),
    ("data:text/html,<p>", opaque()),
    ("about:blank", "https://ads.net/^0https://example.com"),
])
async def test_a_frame_of_another_site_is_left_alone(chrome, url, key):
    chrome.add("f", url, key)
    await browser_site_clear.clear("ws://test", SITE)
    assert chrome.frame("f")["url"] == url
    assert not [method for method, *_ in chrome.sent if method == "Page.navigate"]
    assert chrome.closed() == []


@pytest.mark.asyncio
@pytest.mark.parametrize("reason", ["Internal error", browser_site_frames.NO_STORAGE + ".", ""])
async def test_a_frame_whose_site_cannot_be_read_fails_the_clear(chrome, reason):
    chrome.add("f", "about:blank", CdpCallError("This page couldn't be checked", reason))
    with pytest.raises(CdpCallError):
        await browser_site_clear.clear("ws://test", SITE)


@pytest.mark.asyncio
async def test_a_frame_that_goes_away_while_it_is_read_does_not_fail_the_clear(chrome):
    chrome.add("f", "about:blank", KEY)
    call_in = chrome.call_in

    async def vanishing(session, method, **params):
        if method == "Storage.getStorageKeyForFrame":
            chrome.pages = [row for row in chrome.pages if row["targetId"] != "f"]
            raise CdpCallError("This page couldn't be checked", "Session with given id not found.")
        return await call_in(session, method, **params)
    chrome.call_in = vanishing
    await browser_site_clear.clear("ws://test", SITE)
    assert chrome.closed() == []


@pytest.mark.asyncio
async def test_a_frame_put_back_before_the_deletes_is_blanked_again_and_its_data_deleted_again(chrome):
    chrome.add("f", f"{SITE}/account", KEY)
    chrome.put_back = 1
    await browser_site_clear.clear("ws://test", SITE)
    assert chrome.frame("f")["url"] == EMPTY
    assert not chrome.saved
    assert chrome.closed() == []


@pytest.mark.asyncio
async def test_a_page_that_keeps_putting_the_frame_back_closes_and_the_others_stay(chrome):
    chrome.add("f", f"{SITE}/account", KEY)
    chrome.put_back = 100
    close = chrome.call_in

    async def closing(session, method, **params):
        if method == "Target.closeTarget":  # the frame goes with its page
            chrome.pages = [row for row in chrome.pages if row.get("parentId") != params["targetId"]]
        return await close(session, method, **params)
    chrome.call_in = closing
    await browser_site_clear.clear("ws://test", SITE)
    assert chrome.closed() == ["shop"]
    assert not chrome.saved
    # The deletes after the page closed are the last ones: nothing of the site was open after them.
    names = [method for method, _ in chrome.calls]
    assert max(i for i, name in enumerate(names) if name == "Storage.clearDataForOrigin") > names.index("Target.closeTarget")


@pytest.mark.asyncio
@pytest.mark.parametrize("answer", [{}, {"errorText": "net::ERR_BLOCKED_BY_CSP"}])
async def test_a_frame_whose_new_document_answers_the_tree_request_counts_as_blank(chrome, answer):
    """A hanging frame sends no report of its own, and a strict page turns the address into an error page."""
    chrome.add("f", f"{SITE}/account", KEY)
    chrome.report, chrome.answer = "tree", answer
    await browser_site_clear.clear("ws://test", SITE)
    assert chrome.frame("f")["url"] == EMPTY
    assert chrome.closed() == []


@pytest.mark.asyncio
@pytest.mark.parametrize("answer", [{}, {"errorText": "net::ERR_BLOCKED_BY_CSP"}])
async def test_a_frame_that_does_not_go_blank_costs_only_its_own_page(chrome, answer):
    """Chrome's answer, its error, and a report about another document never count as the frame having changed."""
    chrome.answer = answer
    chrome.add("middle", "https://ads.net/", AssertionError("not read"))
    chrome.add("f", f"{SITE}/account", KEY, parent="middle")
    chrome.add("g", f"{SITE}/widget", KEY, parent="other")
    chrome.stuck = {"f"}
    call_in = chrome.call_in

    async def closing(session, method, **params):
        if method == "Target.closeTarget":
            chrome.pages = [row for row in chrome.pages if row["targetId"] not in ("middle", "f")]
        return await call_in(session, method, **params)
    chrome.call_in = closing
    await browser_site_clear.clear("ws://test", SITE)
    assert chrome.closed() == ["shop"]
    assert [(row["targetId"], row["url"]) for row in chrome.pages] == [("other", "https://other.org/"), ("g", EMPTY)]
    sent = [method for method, *_ in chrome.sent]
    assert sent.count("Page.navigate") == 2  # both were sent off in the one round


@pytest.mark.asyncio
async def test_a_site_still_open_after_every_round_fails_the_clear(chrome):
    chrome.add("f", f"{SITE}/account", KEY)
    chrome.put_back = 100
    call_in = chrome.call_in

    async def reopening(session, method, **params):
        result = await call_in(session, method, **params)
        if method == "Target.closeTarget":
            chrome.pages.insert(0, {"type": "page", "targetId": params["targetId"] + "+", "url": "https://shop.org/"})
            chrome.frame("f")["parentId"] = params["targetId"] + "+"
        return result
    chrome.call_in = reopening
    with pytest.raises(RuntimeError, match="still open"):
        await browser_site_clear.clear("ws://test", SITE)


@pytest.mark.asyncio
async def test_the_frames_own_leave_prompt_is_accepted(chrome):
    chrome.add("f", f"{SITE}/account", KEY)
    chrome.prompts = [{"type": "beforeunload", "frameId": "f"}]
    await browser_site_clear.clear("ws://test", SITE)
    assert [(session, params) for method, session, params in chrome.sent if method == "Page.handleJavaScriptDialog"] == [
        ("shop", {"accept": True})]
    assert chrome.closed() == []


@pytest.mark.asyncio
@pytest.mark.parametrize("dialog", [
    {"type": "confirm", "frameId": "f"}, {"type": "alert", "frameId": "shop"}, {"type": "prompt"},
    {"type": "beforeunload", "frameId": "shop"}, {"type": "beforeunload"},
])
async def test_no_other_dialog_is_ever_answered(chrome, dialog):
    chrome.add("f", f"{SITE}/account", KEY)
    chrome.prompts = [dialog]
    call_in = chrome.call_in

    async def closing(session, method, **params):
        if method == "Target.closeTarget":
            chrome.pages = [row for row in chrome.pages if row["targetId"] != "f"]
        return await call_in(session, method, **params)
    chrome.call_in = closing
    await browser_site_clear.clear("ws://test", SITE)
    assert not [method for method, *_ in chrome.sent if method == "Page.handleJavaScriptDialog"]
    assert chrome.closed() == ["shop"]  # the frame never went blank


@pytest.mark.asyncio
async def test_the_deletes_wait_until_a_closed_page_is_gone(chrome):
    chrome.pages.insert(0, {"type": "page", "targetId": "own", "url": SITE})
    call_in, listed = chrome.call_in, []

    async def slow_close(session, method, **params):
        if method == "Target.closeTarget":
            asyncio.get_running_loop().call_later(0.05, chrome.pages.pop, 0)
            chrome.calls.append((method, params))
            return {"success": True}
        if method.startswith("Storage.clearData"):
            listed.append(any(row["targetId"] == "own" for row in chrome.pages))
        return await call_in(session, method, **params)
    chrome.call_in = slow_close
    await browser_site_clear.clear("ws://test", SITE)
    assert listed and not any(listed)


@pytest.mark.asyncio
async def test_the_frames_own_host_is_cleared_too(chrome):
    """That host has no cookie and wasn't recorded; only its frame names it."""
    chrome.workers = {"https://second.example.com", "https://other.org"}
    chrome.add("f", "about:blank", "https://second.example.com/^0https://shop.org")
    await browser_site_clear.clear("ws://test", SITE)
    assert chrome.workers == {"https://other.org"}


@pytest.mark.asyncio
async def test_a_blank_page_the_site_opened_closes_and_another_sites_stays(chrome):
    chrome.pages += [{"type": "page", "targetId": name, "url": "about:blank"} for name in ("own", "theirs", "nobodys")]
    chrome.keys = {"own": "https://second.example.com/", "theirs": "https://shop.org/"}
    chrome.workers = {"https://second.example.com"}
    await browser_site_clear.clear("ws://test", SITE)
    assert chrome.closed() == ["own"] and not chrome.workers


@pytest.mark.asyncio
@pytest.mark.parametrize("row", [
    {"type": "iframe", "targetId": "late", "url": f"{SITE}/account", "parentId": "shop"},
    {"type": "page", "targetId": "late", "url": SITE},
    {"type": "page", "targetId": "late", "url": "about:blank"},
])
async def test_one_that_goes_away_while_it_is_read_means_another_delete(chrome, row):
    """It was open after the round's delete, so what it saved since then is still there."""
    call_in, reads = chrome.call_in, []

    async def brief(session, method, **params):
        if method == "Target.attachToTarget" and params["targetId"] == "late":
            chrome.pages.remove(row)
            chrome.workers.add(SITE)
            raise CdpCallError("This page couldn't be checked", "No target with given id found")
        result = await call_in(session, method, **params)
        if method == "Storage.getCookies":
            reads.append(method)
            if len(reads) == 3:  # the first round's re-read, right after its deletes
                chrome.pages.append(row)
        return result
    chrome.call_in = brief
    await browser_site_clear.clear("ws://test", SITE)
    assert row not in chrome.pages and len(reads) > 3
    assert SITE not in chrome.workers
