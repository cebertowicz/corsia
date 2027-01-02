"""A page or frame that has crashed fails each check that asks it, over a fake Chrome behind the real CDP client.

The fake answers as Chrome does: a crashed page or frame stays attached and answers no question about its content.
Inspector.enable is answered, and makes Chrome say that it crashed; so are the questions in BY_CHROME.
"""
import asyncio
import json

import pytest

from host_access import (
    browser_cdp, browser_cdp_frames, browser_dom_write, browser_fill_marks, browser_history, browser_login_capture_cdp,
    browser_login_page, browser_shown_password, browser_text_fields, browser_upload,
)
from host_access.browser_cli import CommandResult
from host_access.browser_dom_hit import Located
from host_access.browser_session_state import BrowserSessionError
from tests.test_browser_password_guard import clean_password_guard  # noqa: F401 - autouse fixture

BOX = {"model": {"border": [0, 0, 10, 0, 10, 10, 0, 10], "content": [0, 0, 10, 0, 10, 10, 0, 10]}}
VIEW = {"cssVisualViewport": {"pageX": 0, "pageY": 0, "clientWidth": 800, "clientHeight": 600}}

# Asked by a held reload, and answered by Chrome's own process whatever became of the page.
BY_CHROME = {"Page.stopLoading", "Fetch.disable"}


class Chrome:
    """One connection to a page holding a password field, or a cross-site frame "one" that holds it.

    ``crash`` is (session, method): that session crashes as it is asked `method`, or had crashed earlier (method None).
    ``refuses`` answers the question it crashed on with an error; otherwise that question gets no answer.
    """

    def __init__(self, crash=None, *, refuses=False, framed=False):
        self.crash, self.refuses, self.framed = crash, refuses, framed
        self.crashed = {crash[0]} if crash and crash[1] is None else set()
        self.said, self.asked = asyncio.Queue(), []

    def _say(self, message, session):
        self.said.put_nowait(json.dumps(message if session is None else {**message, "sessionId": session}))

    async def send(self, text):
        sent = json.loads(text)
        method, session = sent["method"], sent.get("sessionId")
        self.asked.append((session, method))
        reply = {"id": sent["id"], "result": self._answer(session, method, sent["params"])}
        crashes = (session, method) == self.crash and session not in self.crashed
        if method == "Inspector.enable" and session in self.crashed:
            self._say({"method": "Inspector.targetCrashed", "params": {}}, session)
        elif session in self.crashed and method not in BY_CHROME:
            return
        elif crashes:
            self.crashed.add(session)
            reply = {"id": sent["id"], "error": {"code": -32000, "message": "Target crashed"}} if self.refuses else None
        if method == "Target.setAutoAttach" and session is None and self.framed:
            self._say({"method": "Target.attachedToTarget", "params": {
                "sessionId": "one", "targetInfo": {"type": "iframe", "targetId": "target-one"}}}, None)
        if reply is not None:
            self._say(reply, session)
        if crashes:
            self._say({"method": "Inspector.targetCrashed", "params": {}}, session)

    async def recv(self):
        return await self.said.get()

    async def close(self):
        pass

    def _answer(self, session, method, _params):
        holds = (session == "one") == self.framed
        frame = "target-one" if session else "top"
        return {
            "Page.getFrameTree": {"frameTree": {"frame": {"id": frame, "loaderId": f"visit-{frame}", "url": "https://shop.example/"}}},
            "Page.getLayoutMetrics": VIEW,
            "Page.createIsolatedWorld": {"executionContextId": 7},
            "DOM.getDocument": {"root": {"nodeId": 1}},
            "DOM.performSearch": {"searchId": "search", "resultCount": int(holds)},
            "DOM.getSearchResults": {"nodeIds": [5]},
            "DOM.describeNode": {"node": {"nodeName": "INPUT", "nodeId": 5, "backendNodeId": 5, "attributes": ["type", "password"]}},
            "DOM.getBoxModel": BOX,
            "DOM.getNodeForLocation": {"nodeId": 5, "backendNodeId": 5, "frameId": frame},
            "DOM.getFrameOwner": {"backendNodeId": 10},
            "DOM.resolveNode": {"object": {"objectId": "node"}},
            "Runtime.callFunctionOn": {"result": {"value": True}},
        }.get(method, {})


@pytest.fixture
def chrome(monkeypatch):
    def behind(*args, kind=Chrome, **options):
        page = kind(*args, **options)

        async def connect(*_args, **_options):
            return page

        monkeypatch.setattr(browser_cdp.websockets, "connect", connect)
        return page

    return behind


async def _ends(check):
    """The check's answer, or a failed test if it is still waiting: a stopped check asks once more as it closes its search."""
    task = asyncio.ensure_future(check)
    if not (await asyncio.wait({task}, timeout=1))[0]:
        for _ in range(2):
            task.cancel()
            await asyncio.sleep(0)
        pytest.fail("the check did not end")
    return task.result()


async def _probe():
    return await _ends(browser_cdp.page_password_probe("ws://page.test", {}))


@pytest.mark.asyncio
@pytest.mark.parametrize("framed", [False, True])
async def test_a_page_that_answers_is_checked_through(chrome, framed):
    page = chrome(framed=framed)
    probe = await _probe()
    assert len(probe.shown_nodes) == 1 and probe.shown_nodes == probe.visible_nodes == probe.present_nodes
    # Each session is asked for its crash before anything else.
    for session in (None, "one") if framed else (None,):
        assert next(method for asked, method in page.asked if asked == session) == "Inspector.enable"


@pytest.mark.asyncio
@pytest.mark.parametrize("refuses", [False, True], ids=["no answer", "an error"])
@pytest.mark.parametrize("framed", [False, True], ids=["page", "frame"])
@pytest.mark.parametrize("asked", [
    None, "Page.getFrameTree", "DOM.getDocument", "DOM.performSearch", "DOM.getSearchResults", "DOM.describeNode",
    "Target.setAutoAttach", "DOM.getBoxModel", "Page.createIsolatedWorld", "DOM.resolveNode", "Runtime.callFunctionOn"])
async def test_a_crash_before_or_during_a_check_fails_it(chrome, asked, framed, refuses):
    """It never reads as a page with no password field, or with one that doesn't show."""
    page = chrome(("one" if framed else None, asked), framed=framed, refuses=refuses)
    with pytest.raises(BrowserSessionError, match=browser_cdp_frames.PAGE_CHECK_FAILED):
        await _probe()
    assert page.crashed


async def _command(args, _timeout):
    data = {"box": {"x": 0, "y": 0, "width": 10, "height": 10}, "html": {"html": ""}}.get(args[1])
    return CommandResult(0, json.dumps({"data": data}), "")


# Each asks the page itself.
CHECKS = {
    "which document a tab shows": lambda: browser_shown_password._visit("ws://page.test"),
    "the pane's fields": lambda: browser_text_fields.probe_fields("ws://page.test", 800, 600),
    "a click": lambda: browser_dom_write.shared_action(_command, "ws://page.test", ("click", "#go")),
    "the node a ref names": lambda: browser_dom_write.target_node(_command, "ws://page.test", "#go"),
    "an upload": lambda: browser_upload.attach(_command, "ws://page.test", "#file", ["/made-up"], 5, "thread"),
    "a page opened fresh": lambda: browser_history.reopen_fresh("ws://page.test"),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("check", CHECKS.values(), ids=CHECKS)
async def test_every_other_check_of_a_crashed_page_fails(chrome, check):
    chrome((None, None))
    with pytest.raises((BrowserSessionError, browser_dom_write.DomWriteRefused)):
        await _ends(check())


@pytest.mark.asyncio
async def test_a_crashed_page_names_no_document_and_no_dropdown(chrome):
    chrome((None, None))
    assert await _ends(browser_fill_marks._page("ws://page.test")) is None
    assert await _ends(browser_dom_write.is_dropdown(_command, "ws://page.test", "#go")) is False


@pytest.mark.asyncio
@pytest.mark.parametrize("asked, framed", [("DOM.getBoxModel", False), ("DOM.getNodeForLocation", False), ("DOM.getBoxModel", True)],
                         ids=["a field's box", "what is at its place", "a frame's box"])
async def test_a_crash_while_the_panes_fields_are_read_fails_the_read(chrome, asked, framed):
    chrome((None, asked), refuses=True, framed=framed)
    with pytest.raises(BrowserSessionError, match=browser_cdp_frames.PAGE_CHECK_FAILED):
        await _ends(browser_text_fields.probe_fields("ws://page.test", 800, 600))


@pytest.mark.asyncio
async def test_a_caller_that_does_not_ask_for_crashes_keeps_its_own_time_limit(chrome):
    chrome((None, "Page.getFrameTree"))
    async with browser_cdp.CdpClient("ws://page.test") as page:
        with pytest.raises(TimeoutError):
            async with asyncio.timeout(0.05):
                await page.call("Page.getFrameTree")


class SignIn(Chrome):
    """The page and frame "one" each hold a filled sign-in form, with a different value; only the frame's names an account."""

    def _answer(self, session, method, params):
        if method == "Page.getFrameTree":
            origin = "https://frame.example" if session else "https://shop.example"
            return {"frameTree": {"frame": {"id": "target-one" if session else "top", "loaderId": "visit", "securityOrigin": origin}}}
        if method == "Runtime.evaluate" and params["expression"] == browser_login_capture_cdp.READ_ACCOUNT:
            return {"result": {"value": "person" if session else None}}
        if method == "Runtime.evaluate":
            return {"result": {"value": {"passwords": 1}}}
        if method == "Runtime.callFunctionOn" and params["functionDeclaration"] == browser_login_capture_cdp.READ_LOGIN:
            return {"result": {"value": [f"typed in {session}", "person"]}}
        return super()._answer(session, method, params)


async def _typed_login(page):
    frame = browser_cdp_frames.document_key(10, "visit")
    nodes = frozenset({5, browser_cdp_frames.node_key(frame, 5)})
    _, frames = await browser_login_capture_cdp.frame_tree(page)
    return await browser_login_capture_cdp.read_login(page, nodes, frames, "capture", bool)


async def _account(page):
    _, frames = await browser_login_capture_cdp.frame_tree(page)
    return await browser_login_capture_cdp.read_account(page, frames, "capture", bool)


# Each saved-login read, what it answers on this page, and a question it asks the frame on the way.
FORM = (lambda page: browser_login_page.find_form(page, "https://shop.example", str), "no_field")
LISTED = (browser_login_page.listing_origin, None)
TYPED, ACCOUNT = (_typed_login, None), (_account, ("https://frame.example", "person"))
SIGN_IN_READS = [
    (*FORM, None), (*FORM, "Page.createIsolatedWorld"), (*FORM, "Runtime.evaluate"), (*LISTED, "Runtime.evaluate"),
    (*TYPED, None), (*TYPED, "Page.createIsolatedWorld"), (*TYPED, "DOM.resolveNode"), (*TYPED, "Runtime.callFunctionOn"),
    (*ACCOUNT, None), (*ACCOUNT, "Page.createIsolatedWorld"), (*ACCOUNT, "Runtime.evaluate"),
]


async def _sign_in(read):
    async with browser_cdp.CdpClient("ws://page.test") as page:
        return await _ends(read(page))


@pytest.mark.asyncio
@pytest.mark.parametrize("read, answer, asked", SIGN_IN_READS)
async def test_a_saved_login_read_never_answers_without_a_crashed_frame(chrome, read, answer, asked):
    """The page's own form is not the only one when a frame's form couldn't be read."""
    chrome(kind=SignIn, framed=True)
    assert await _sign_in(read) == answer
    page = chrome(("one", asked), kind=SignIn, framed=True)
    with pytest.raises(BrowserSessionError, match=browser_cdp_frames.PAGE_CHECK_FAILED):
        await _sign_in(read)
    assert page.crashed


@pytest.mark.asyncio
async def test_a_crash_during_a_held_reload_fails_the_fresh_page(chrome, monkeypatch):
    monkeypatch.setattr(browser_history, "RELOAD_SECONDS", 0.05)

    class Entry(Chrome):
        def _answer(self, session, method, params):
            if method == "Page.getNavigationHistory":
                return {"currentIndex": 0, "entries": [{"url": "https://shop.example/#cart"}]}
            return super()._answer(session, method, params)

    page = chrome((None, "Page.reload"), kind=Entry)
    with pytest.raises(BrowserSessionError, match=browser_cdp_frames.PAGE_CHECK_FAILED):
        await _ends(browser_history.reopen_fresh("ws://page.test"))
    assert page.crashed


@pytest.mark.asyncio
@pytest.mark.parametrize("crashed", [None, "one"], ids=["its own page", "a frame it isn't in"])
async def test_a_crash_during_a_write_doesnt_say_that_nothing_was_done(chrome, crashed):
    """Chrome may have run the write before the crash, and may have crashed because of it."""
    class Writes(Chrome):
        async def send(self, text):
            if json.loads(text)["method"] == "Runtime.callFunctionOn":
                self.crashed.add(crashed)
                self._say({"method": "Inspector.targetCrashed", "params": {}}, crashed)
            await super().send(text)

    page = chrome(kind=Writes, framed=True)
    async with browser_cdp.CdpClient("ws://page.test") as cdp:
        await browser_cdp_frames.hear_crash(cdp)
        await browser_cdp_frames.child_frames(cdp, cdp)
        with pytest.raises(BrowserSessionError, match="may or may not have gone through") as unknown:
            await _ends(browser_dom_write.write_to(Located(5, cdp), ("click", "#go")))
    assert not isinstance(unknown.value, browser_dom_write.DomWriteRefused) and page.crashed == {crashed}
    assert unknown.value.may_have_run


@pytest.mark.asyncio
@pytest.mark.parametrize("crashed", [None, "one"], ids=["its own page", "a frame it isn't in"])
async def test_a_crash_after_a_fill_is_in_doesnt_report_the_fill_as_failed(chrome, crashed):
    """The page has already said that the fill applied; only its mark in the pane is still to be placed."""
    class Labels(Chrome):
        async def send(self, text):
            if "this.labels" in text:
                self.crashed.add(crashed)
                self._say({"method": "Inspector.targetCrashed", "params": {}}, crashed)
            await super().send(text)

        def _answer(self, session, method, params):
            return {"result": {"value": "ok"}} if method == "Runtime.callFunctionOn" else super()._answer(session, method, params)

    page, marked = chrome(kind=Labels, framed=True), []
    async with browser_cdp.CdpClient("ws://page.test") as cdp:
        await browser_cdp_frames.hear_crash(cdp)
        await browser_cdp_frames.child_frames(cdp, cdp)
        assert await _ends(browser_dom_write.write_to(Located(5, cdp), ("fill", "#name", "Ada"), lambda *places: marked.append(places))) == "ok"
    assert page.crashed == {crashed} and not marked


@pytest.mark.asyncio
async def test_a_click_in_a_page_that_had_crashed_cant_have_run(chrome):
    page = chrome((None, None))
    with pytest.raises(browser_dom_write.DomWriteRefused) as refused:
        await _ends(CHECKS["a click"]())
    assert not refused.value.may_have_run and (None, "Runtime.callFunctionOn") not in page.asked


@pytest.mark.asyncio
@pytest.mark.parametrize("asked", ["Page.createIsolatedWorld", "DOM.resolveNode"])
async def test_a_crash_before_a_write_is_a_refusal(chrome, asked):
    page = chrome((None, asked))
    async with browser_cdp.CdpClient("ws://page.test") as cdp:
        await browser_cdp_frames.hear_crash(cdp)
        with pytest.raises(browser_dom_write.DomWriteRefused):
            await _ends(browser_dom_write.write_to(Located(5, cdp), ("click", "#go")))
    assert (None, "Runtime.callFunctionOn") not in page.asked


@pytest.mark.asyncio
@pytest.mark.parametrize("asked, says", [
    ("DOM.setFileInputFiles", "may or may not have gone through"), ("Runtime.evaluate", "nothing was uploaded")])
async def test_a_crash_during_an_upload_says_nothing_was_uploaded_only_before_the_files_go(chrome, monkeypatch, asked, says):
    class Upload(Chrome):
        def _answer(self, session, method, params):
            if method == "Runtime.evaluate":
                return {"result": {"subtype": "node", "objectId": "field"}}
            return super()._answer(session, method, params)

    async def marked(*_args):
        return None

    async def mark(_args, _timeout):
        return CommandResult(0, json.dumps({"data": {"value": "token 0"}}), "")

    monkeypatch.setattr(browser_upload, "_call", marked)
    monkeypatch.setattr(browser_upload.secrets, "token_hex", lambda *_: "token")
    monkeypatch.setattr(browser_upload, "emit_product_event", lambda *_args, **_kwargs: None)
    page = chrome((None, asked), kind=Upload)
    with pytest.raises(BrowserSessionError, match=says):
        await _ends(browser_upload.attach(mark, "ws://page.test", "#file", ["/made-up"], 5, "thread"))
    assert page.crashed
