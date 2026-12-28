"""A site clear closes the pages that hold one of the site's frames, and looks once more after its deletes."""
import asyncio
from types import SimpleNamespace

import pytest

from host_access import browser_site_clear
from host_access.browser_session_state import CdpCallError
from tests.test_browser_site_clear import FakeCdp

SITE = "https://login.example.com"
KEY = "https://login.example.com/^0https://shop.org"


def refused(reason):
    return CdpCallError("This page couldn't be checked", reason)


def opaque():
    return refused(browser_site_clear.NO_STORAGE)


class FramedCdp(FakeCdp):
    """Two pages of other sites, "shop" and "other", and the frames a test adds. A key that is an exception is raised."""

    def __init__(self):
        super().__init__()
        self.pages = [{"type": "page", "targetId": "shop", "url": "https://shop.org/"},
                      {"type": "page", "targetId": "other", "url": "https://other.org/"}]
        self.keys = {}
        self.saved = set()
        self.before = {}  # method: called with its params before Chrome answers
        self.after = {}

    def add(self, target, url, key=None, parent="shop"):
        self.pages.append({"type": "iframe" if parent else "page", "targetId": target, "url": url, "parentId": parent})
        self.keys[target] = key or opaque()
        if isinstance(key, str):
            self.saved.add(key)

    def remove(self, target):
        self.pages = [row for row in self.pages if target not in (row["targetId"], row.get("parentId"))]

    async def call_in(self, session, method, **params):
        if method in self.before:
            self.before[method](params)
        result = await self._answer(session, method, **params)
        if method in self.after:
            self.after[method](params)
        return result

    async def _answer(self, session, method, **params):
        if method == "Storage.getStorageKeyForFrame":
            key = self.keys.get(params["frameId"]) or opaque()  # a page at about:blank no site opened has no key
            if isinstance(key, Exception):
                raise key
            return {"storageKey": key}
        if method == "Storage.clearDataForStorageKey":
            self.saved.discard(params["storageKey"])
        result = await super().call_in(session, method, **params)
        if method == "Target.closeTarget":
            self.remove(params["targetId"])
        return result

    def closed(self):
        return [params["targetId"] for method, params in self.calls if method == "Target.closeTarget"]


@pytest.fixture
def chrome(monkeypatch):
    fake = FramedCdp()
    monkeypatch.setattr(browser_site_clear.browser_cdp, "CdpClient", lambda *_a, **_kw: fake)
    monkeypatch.setattr(browser_site_clear.browser_cdp, "BROWSER_CALL_TIMEOUT", 0.2)
    monkeypatch.setattr(browser_site_clear, "DELETE_WAIT", 0)
    return fake


@pytest.mark.asyncio
@pytest.mark.parametrize(("url", "key"), [
    (f"{SITE}/account", KEY),
    ("https://other.example.com/", "https://other.example.com/^0https://shop.org"),
    (f"blob:{SITE}/1b2c", KEY),
    ("about:blank", KEY),
    (f"{SITE}/in-a-data-page", "https://login.example.com/^4123^5456^6"),
    (f"{SITE}/sandboxed", None),
    (f"blob:{SITE}/sandboxed", None),
])
async def test_a_page_with_a_frame_of_the_site_closes_and_the_others_stay(chrome, url, key):
    chrome.add("f", url, key)
    await browser_site_clear.clear("ws://test", SITE)
    assert chrome.closed() == ["shop"]
    assert not chrome.saved
    assert [row["targetId"] for row in chrome.pages] == ["other"]


@pytest.mark.asyncio
async def test_a_frame_inside_another_sites_frame_closes_the_page_around_both(chrome):
    chrome.add("middle", "https://ads.net/")
    chrome.add("f", f"{SITE}/account", KEY, parent="middle")
    chrome.after["Target.closeTarget"] = lambda _params: chrome.remove("middle")
    await browser_site_clear.clear("ws://test", SITE)
    assert chrome.closed() == ["shop"]


@pytest.mark.asyncio
@pytest.mark.parametrize(("url", "key"), [
    ("https://ads.net/", AssertionError("a frame at another site's address is not read")),
    ("about:blank", "https://ads.net/^0https://shop.org"),
    ("data:text/html,<p>", None),
    ("about:blank", "https://ads.net/^0https://example.com"),
])
async def test_a_page_with_a_frame_of_another_site_stays(chrome, url, key):
    chrome.add("f", url, key)
    await browser_site_clear.clear("ws://test", SITE)
    assert chrome.closed() == []


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [
    refused("Internal error"), refused(browser_site_clear.NO_STORAGE + "."), refused(""), asyncio.TimeoutError(),
    refused(browser_site_clear.GONE[0]),  # Chrome says it is gone, and still lists it
])
async def test_a_frame_whose_site_cannot_be_read_fails_the_clear(chrome, error):
    chrome.add("f", "about:blank", error)
    with pytest.raises(type(error)):
        await browser_site_clear.clear("ws://test", SITE)
    assert not [method for method, _ in chrome.calls if method == "Storage.clearDataForOrigin"]


@pytest.mark.asyncio
@pytest.mark.parametrize("reason", browser_site_clear.GONE)
async def test_a_blank_frame_that_goes_away_while_it_is_read_does_not_fail_the_clear(chrome, reason):
    """In either look: this one is put back before the second."""
    chrome.add("f", "about:blank", refused(reason))
    frame = chrome.pages[-1]
    chrome.before["Storage.getStorageKeyForFrame"] = lambda _params: chrome.remove("f")
    chrome.after["Storage.clearDataForOrigin"] = lambda _params: frame in chrome.pages or chrome.pages.append(frame)
    await browser_site_clear.clear("ws://test", SITE)
    assert chrome.closed() == [] and frame not in chrome.pages


@pytest.mark.asyncio
@pytest.mark.parametrize("url", [f"{SITE}/popup", "about:blank"])
async def test_a_page_that_closes_itself_while_it_is_read_does_not_fail_the_clear(chrome, url):
    chrome.pages.insert(0, {"type": "page", "targetId": "popup", "url": url})

    def leave(_params):
        if any(row["targetId"] == "popup" for row in chrome.pages):
            chrome.remove("popup")
            raise refused(browser_site_clear.GONE[1])
    chrome.before["Page.getFrameTree"] = leave
    await browser_site_clear.clear("ws://test", SITE)
    assert chrome.closed() == []
    assert ("Network.enable", "shop") in chrome.sessions  # not through the page that went away


def no_answer(chrome, page, *, gone=True, check_answers=True):
    """The page never answers. By the time that is noticed it has gone, unless `gone` is false."""
    plain = chrome._answer
    asked = []

    async def answer(session, method, **params):
        if method == "Page.getFrameTree" and session == page:
            asked.append(page)
            if gone:
                chrome.remove(page)
            await asyncio.Event().wait()
        if method == "Target.getTargets" and asked and not check_answers:
            await asyncio.Event().wait()
        return await plain(session, method, **params)
    chrome._answer = answer


@pytest.mark.asyncio
async def test_a_page_that_has_gone_counts_as_closed_and_its_hosts_data_is_deleted(chrome):
    chrome.workers = {"https://second.example.com", "https://other.org"}
    chrome.pages.insert(0, {"type": "page", "targetId": "second", "url": "https://second.example.com/"})
    no_answer(chrome, "second")
    await browser_site_clear.clear("ws://test", SITE)
    assert chrome.closed() == [] and chrome.workers == {"https://other.org"}


@pytest.mark.asyncio
@pytest.mark.parametrize("how", [{"gone": False}, {"check_answers": False}])
@pytest.mark.parametrize("page", ["shop", "second"])
async def test_a_page_that_gives_no_answer_and_is_not_shown_to_be_gone_fails_the_clear(chrome, page, how):
    chrome.pages.insert(0, {"type": "page", "targetId": "second", "url": SITE})
    no_answer(chrome, page, **how)
    with pytest.raises(TimeoutError):
        await browser_site_clear.clear("ws://test", SITE)
    assert not [method for method, _ in chrome.calls if method == "Storage.clearDataForOrigin"]


@pytest.mark.asyncio
async def test_a_blank_page_that_gives_no_answer_fails_the_clear_even_when_it_has_gone(chrome):
    chrome.pages.insert(0, {"type": "page", "targetId": "second", "url": "about:blank"})
    no_answer(chrome, "second")
    with pytest.raises(TimeoutError):
        await browser_site_clear.clear("ws://test", SITE)


@pytest.mark.asyncio
async def test_a_frame_is_read_before_the_page_around_it(chrome):
    chrome.add("f", f"{SITE}/account", KEY)  # listed after its page
    no_answer(chrome, "shop")
    await browser_site_clear.clear("ws://test", SITE)
    assert not chrome.saved


@pytest.mark.asyncio
@pytest.mark.parametrize("busy", ["", "Target.closeTarget"])
async def test_the_deletes_start_no_sooner_than_the_wait_after_the_scripts_stopped(chrome, monkeypatch, busy):
    """Time spent on closing pages counts toward the wait, time spent on stopping scripts and workers doesn't, and
    Chrome's list is read after it."""
    chrome.add("f", f"{SITE}/account", KEY)
    clock, slept, listed, deleted = [100.0], [], [], []

    async def sleep(seconds):
        slept.append(seconds)
        clock[0] += max(0, seconds)
        await asyncio.sleep(0)
    monkeypatch.setattr(browser_site_clear, "DELETE_WAIT", 1.0)
    # Only this module's clock and sleep: the event loop uses the shared ones.
    monkeypatch.setattr(browser_site_clear, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    monkeypatch.setattr(browser_site_clear, "asyncio", SimpleNamespace(**{**vars(asyncio), "sleep": sleep}))

    def spend(_params):
        clock[0] += 0.75
    if busy:
        chrome.before[busy] = spend

    async def read_list(_cdp, _domain):
        listed.append(clock[0])
    monkeypatch.setattr(browser_site_clear, "_stored", read_list)
    stopping = []
    for name in ("_stop_scripts", "_end_shared_workers"):
        async def stop(*args, step=getattr(browser_site_clear, name)):
            await step(*args)
            stopping.append(step)
            clock[0] += 2
        monkeypatch.setattr(browser_site_clear, name, stop)
    chrome.before["Storage.clearDataForOrigin"] = lambda _params: deleted.append(clock[0])
    await browser_site_clear.clear("ws://test", SITE, ask_chrome=True)
    assert len(stopping) == 2  # so the stop ended at 104
    assert listed == [105.0] and deleted[0] == 105.0 and slept[-1] == (0.25 if busy else 1.0)


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [refused("Internal error"), asyncio.TimeoutError()])
async def test_a_frame_that_goes_away_with_any_other_error_fails_the_clear(chrome, error):
    chrome.add("f", "about:blank", error)
    chrome.before["Storage.getStorageKeyForFrame"] = lambda _params: chrome.remove("f")
    with pytest.raises(type(error)):
        await browser_site_clear.clear("ws://test", SITE)


@pytest.mark.asyncio
@pytest.mark.parametrize(("url", "key", "parent"), [
    (SITE, None, None), (f"{SITE}/account", KEY, "other"), (f"blob:{SITE}/1b2c", None, "other"),
    ("about:blank", KEY, "other"), ("about:blank", "https://second.example.com/", None),
])
async def test_the_site_open_again_after_the_deletes_fails_the_clear(chrome, url, key, parent):
    chrome.after["Storage.clearDataForOrigin"] = lambda _params: "late" in chrome.keys or chrome.add("late", url, key, parent)
    with pytest.raises(RuntimeError, match="still open"):
        await browser_site_clear.clear("ws://test", SITE)
    assert chrome.closed() == []  # the look after the deletes only reads


@pytest.mark.asyncio
@pytest.mark.parametrize(("url", "parent"), [(SITE, None), (f"{SITE}/account", "other"), (f"blob:{SITE}/1b2c", "other")])
async def test_the_site_gone_again_during_that_look_still_fails_the_clear(chrome, url, parent):
    """Its address names the site, so it may have saved data after the deletes."""
    chrome.after["Storage.clearDataForOrigin"] = lambda _params: "late" in chrome.keys or chrome.add("late", url, None, parent)

    def leave(params):
        if params["targetId"] == "late":
            chrome.remove("late")
            raise refused(browser_site_clear.GONE[0])
    chrome.before["Target.attachToTarget"] = leave
    with pytest.raises(RuntimeError, match="still open"):
        await browser_site_clear.clear("ws://test", SITE)


@pytest.mark.asyncio
async def test_a_cookie_set_during_that_look_fails_the_clear(chrome):
    looks = []

    def set_one(_params):
        looks.append(1)
        if len(looks) == 2:
            chrome.cookies.append({"name": "sid", "value": "late", "domain": "login.example.com", "path": "/"})
    chrome.after["Target.getBrowserContexts"] = set_one
    with pytest.raises(RuntimeError, match="cookies remain"):
        await browser_site_clear.clear("ws://test", SITE)


@pytest.mark.asyncio
async def test_the_deletes_wait_until_a_closed_page_is_gone(chrome):
    chrome.add("f", f"{SITE}/account", KEY)
    remove, listed = chrome.remove, []
    chrome.remove = lambda target: asyncio.get_running_loop().call_later(0.05, remove, target)

    def note(_params):
        listed.append(any(row["targetId"] == "shop" for row in chrome.pages))
    chrome.before["Storage.clearDataForOrigin"] = note
    answer = chrome._answer

    async def confirming(session, method, **params):
        if method == "Target.closeTarget":
            chrome.calls.append((method, params))
            chrome.remove(params["targetId"])
            return {"success": True}
        return await answer(session, method, **params)
    chrome._answer = confirming
    await browser_site_clear.clear("ws://test", SITE)
    assert listed and not any(listed)


@pytest.mark.asyncio
async def test_a_closed_page_that_never_goes_fails_the_clear(chrome):
    chrome.add("f", f"{SITE}/account", KEY)
    answer = chrome._answer

    async def staying(session, method, **params):
        return {"success": True} if method == "Target.closeTarget" else await answer(session, method, **params)
    chrome._answer = staying
    with pytest.raises(asyncio.TimeoutError):
        await browser_site_clear.clear("ws://test", SITE)
    assert not [method for method, _ in chrome.calls if method == "Storage.clearDataForOrigin"]


@pytest.mark.asyncio
async def test_the_frames_own_host_is_cleared_too(chrome):
    """That host has no cookie and wasn't recorded; only its frame names it."""
    chrome.workers = {"https://second.example.com", "https://other.org"}
    chrome.add("f", "about:blank", "https://second.example.com/^0https://shop.org")
    await browser_site_clear.clear("ws://test", SITE)
    assert chrome.workers == {"https://other.org"}


@pytest.mark.asyncio
async def test_a_blank_page_the_site_opened_closes_and_another_sites_stays(chrome):
    chrome.add("own", "about:blank", "https://second.example.com/", parent=None)
    chrome.add("theirs", "about:blank", "https://shop.org/", parent=None)
    chrome.add("nobodys", "about:blank", parent=None)
    chrome.workers = {"https://second.example.com"}
    await browser_site_clear.clear("ws://test", SITE)
    assert chrome.closed() == ["own"] and not chrome.workers


STOP = "Emulation.setScriptExecutionDisabled"


@pytest.mark.asyncio
async def test_the_sites_scripts_and_workers_stop_before_its_page_closes(chrome):
    chrome.add("f", f"{SITE}/account", KEY)
    started = {"f": ["worker"], "worker": ["nested"]}
    answer = chrome._answer

    async def with_workers(session, method, **params):
        if method == "Target.setAutoAttach":
            chrome.attached += [{"sessionId": name, "parentSessionId": session} for name in started.get(session, [])]
        return await answer(session, method, **params)
    chrome._answer = with_workers
    await browser_site_clear.clear("ws://test", SITE)
    done = [method for method, _ in chrome.sessions]
    assert [session for method, session in chrome.sessions if method == STOP] == ["f"]
    ended = [session for method, session in chrome.sessions if method == "Runtime.evaluate"]
    assert ended == ["nested", "worker"]
    assert max(i for i, method in enumerate(done) if method in (STOP, "Runtime.evaluate")) < done.index("Target.closeTarget")


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["dedicated", "shared"])
@pytest.mark.parametrize("answer", [
    {"result": {"description": "function close() {}"}},
    {"result": {"description": "function () { [native code] }"}},
    {"result": {"type": "undefined"}},
    {"result": {"type": "boolean", "value": False}},
    {"result": {"description": browser_site_clear.CHROMES_CLOSE}, "exceptionDetails": {"text": "Uncaught"}},
    {},
])
async def test_a_worker_not_closed_by_chromes_own_close_fails_the_clear(chrome, kind, answer):
    chrome.add("f", f"{SITE}/account", KEY)
    if kind == "shared":
        chrome.pages.append({"type": "shared_worker", "targetId": "worker", "url": f"{SITE}/shared.js"})
    plain = chrome._answer

    async def with_worker(session, method, **params):
        if method == "Target.setAutoAttach" and kind == "dedicated" and session == "f":
            chrome.attached.append({"sessionId": "worker", "parentSessionId": "f"})
        if method == "Runtime.evaluate" and session == "worker":
            return answer
        return await plain(session, method, **params)
    chrome._answer = with_worker
    with pytest.raises(RuntimeError, match="could not be ended"):
        await browser_site_clear.clear("ws://test", SITE)
    assert not [method for method, _ in chrome.calls if method == "Storage.clearDataForOrigin"]


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["dedicated", "shared"])
@pytest.mark.parametrize("unanswered", ["Target.setAutoAttach", "Runtime.terminateExecution", "Runtime.evaluate"])
async def test_a_worker_that_gives_no_answer_fails_the_clear(chrome, kind, unanswered):
    """One that only waits for a slow response included: without an answer, nothing shows that it has ended."""
    chrome.add("f", f"{SITE}/account", KEY)
    if kind == "shared":
        chrome.pages.append({"type": "shared_worker", "targetId": "worker", "url": f"{SITE}/shared.js"})
    plain, asked = chrome._answer, []

    async def with_worker(session, method, **params):
        if method == "Target.setAutoAttach" and kind == "dedicated" and session == "f":
            chrome.attached.append({"sessionId": "worker", "parentSessionId": "f"})
        if method == unanswered and session == "worker":
            asked.append(method)
            await asyncio.Event().wait()
        return await plain(session, method, **params)
    chrome._answer = with_worker
    with pytest.raises(TimeoutError):
        await browser_site_clear.clear("ws://test", SITE)
    assert asked == [unanswered]
    assert not [method for method, _ in chrome.calls if method == "Storage.clearDataForOrigin"]


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [refused(browser_site_clear.GONE[1]), asyncio.TimeoutError()])
async def test_a_page_that_closes_while_its_scripts_stop_does_not_fail_the_clear(chrome, error):
    chrome.add("f", f"{SITE}/account", KEY)

    def leave(_params):
        chrome.remove("shop")
        raise error
    chrome.before[STOP] = leave
    await browser_site_clear.clear("ws://test", SITE)
    assert chrome.closed() == [] and not chrome.saved


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [refused("Internal error"), asyncio.TimeoutError()])
async def test_scripts_that_cannot_be_stopped_fail_the_clear(chrome, error):
    chrome.add("f", f"{SITE}/account", KEY)

    def refuse(_params):
        raise error
    chrome.before[STOP] = refuse
    with pytest.raises(type(error)):
        await browser_site_clear.clear("ws://test", SITE)
    assert not [method for method, _ in chrome.calls if method == "Storage.clearDataForOrigin"]


@pytest.mark.asyncio
async def test_the_connection_that_stopped_the_scripts_stays_until_the_page_is_gone(chrome, monkeypatch):
    """Chrome turns a page's scripts back on when the session that turned them off ends."""
    chrome.add("f", f"{SITE}/account", KEY)
    left_open = []

    async def leave(_self, *_args):
        left_open.append([row["targetId"] for row in chrome.pages])
    monkeypatch.setattr(FramedCdp, "__aexit__", leave)
    await browser_site_clear.clear("ws://test", SITE)
    assert left_open == [["other"]]
    assert "Target.detachFromTarget" not in [method for method, _ in chrome.calls]


@pytest.mark.asyncio
@pytest.mark.parametrize("stays", [False, True])
async def test_the_sites_service_worker_ends_before_the_deletes_and_another_sites_runs_on(chrome, stays):
    for name, url in (("ours", f"{SITE}/service.js"), ("theirs", "https://shop.org/service.js")):
        chrome.pages.append({"type": "service_worker", "targetId": name, "url": url})
    remove, listed = chrome.remove, []
    chrome.remove = lambda target: stays or asyncio.get_running_loop().call_later(0.05, remove, target)
    answer = chrome._answer

    async def ending(session, method, **params):
        if method == "Target.closeTarget":  # Chrome confirms at once, and lists the worker until its task is over
            chrome.calls.append((method, params))
            chrome.remove(params["targetId"])
            return {"success": True}
        return await answer(session, method, **params)
    chrome._answer = ending
    chrome.before["Storage.clearDataForOrigin"] = lambda _params: listed.append([row["targetId"] for row in chrome.pages])
    if stays:
        with pytest.raises(asyncio.TimeoutError):
            await browser_site_clear.clear("ws://test", SITE)
        assert not listed
    else:
        await browser_site_clear.clear("ws://test", SITE)
        assert listed and all("theirs" in names and "ours" not in names for names in listed)
    assert chrome.closed() == ["ours"]


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["service_worker", "shared_worker"])
async def test_a_worker_running_after_the_deletes_fails_the_clear(chrome, kind):
    def start(_params):
        chrome.pages.append({"type": kind, "targetId": "again", "url": f"{SITE}/worker.js"})
        chrome.before.clear()
    chrome.before["Storage.clearDataForOrigin"] = start
    with pytest.raises(RuntimeError, match="still open"):
        await browser_site_clear.clear("ws://test", SITE)


@pytest.mark.asyncio
@pytest.mark.parametrize("gone", [True, False])
@pytest.mark.parametrize("error", [refused(browser_site_clear.GONE[0]), asyncio.TimeoutError()])
async def test_ending_a_service_worker_may_fail_only_when_it_is_gone(chrome, error, gone):
    chrome.pages.append({"type": "service_worker", "targetId": "ours", "url": f"{SITE}/service.js"})

    def fail(_params):
        if gone:
            chrome.remove("ours")
        raise error
    chrome.before["Target.closeTarget"] = fail
    if gone:
        await browser_site_clear.clear("ws://test", SITE)
    else:
        with pytest.raises(type(error)):
            await browser_site_clear.clear("ws://test", SITE)
