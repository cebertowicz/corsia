"""A page or frame that has crashed fails each check that asks it, over a fake Chrome behind the real CDP client.

The fake answers as Chrome does: a crashed page or frame stays attached and answers only Inspector.enable, which also
makes Chrome say that it crashed.
"""
import asyncio
import json

import pytest

from host_access import (
    browser_cdp, browser_cdp_frames, browser_dom_write, browser_fill_marks, browser_history, browser_shown_password,
    browser_text_fields, browser_upload,
)
from host_access.browser_cli import CommandResult
from host_access.browser_session_state import BrowserSessionError
from tests.test_browser_password_guard import clean_password_guard  # noqa: F401 - autouse fixture

BOX = {"model": {"border": [0, 0, 10, 0, 10, 10, 0, 10], "content": [0, 0, 10, 0, 10, 10, 0, 10]}}
VIEW = {"cssVisualViewport": {"pageX": 0, "pageY": 0, "clientWidth": 800, "clientHeight": 600}}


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
        reply = {"id": sent["id"], "result": self._answer(session, method)}
        crashes = (session, method) == self.crash and session not in self.crashed
        if method == "Inspector.enable" and session in self.crashed:
            self._say({"method": "Inspector.targetCrashed", "params": {}}, session)
        elif session in self.crashed:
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

    def _answer(self, session, method):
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
    def behind(*args, **options):
        page = Chrome(*args, **options)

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
    data = {"box": {"x": 0, "y": 0, "width": 10, "height": 10}}.get(args[1])
    return CommandResult(0, json.dumps({"data": data}), "")


# Each asks the page itself, with no time limit of its own.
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
