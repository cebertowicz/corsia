"""get text on a filled page: a target that can't be checked is refused (real pages: test_browser_native)."""
from __future__ import annotations

import asyncio
import json

import pytest

from host_access import browser_editable_text
from host_access.browser_cli import CommandResult
from host_access.browser_session_state import BrowserSessionError

BOX = {"x": 10, "y": 20, "width": 100, "height": 30}


class Page:
    """A page of one document with a closed shadow root. `at_place` is what Chrome answers about the target's place."""

    session_id = None

    def __init__(self, at_place: object = True, broken: str | None = None, silent: str | None = None,
                 elements: int = 1) -> None:
        self.at_place, self.broken, self.silent, self.elements = at_place, broken, silent, elements
        self.attached: list[dict] = []
        self.asked: list[tuple[str, dict]] = []

    async def __aenter__(self) -> Page:
        return self

    async def __aexit__(self, *_: object) -> None:
        return None

    async def call(self, method: str, **params: object) -> dict:
        self.asked.append((method, params))
        if method == self.broken:
            raise BrowserSessionError("This page couldn't be checked")
        if method == self.silent:
            await asyncio.Event().wait()
        answers: dict[str, dict] = {
            "Page.getFrameTree": {"frameTree": {"frame": {"id": "main"}}},
            "Page.createIsolatedWorld": {"executionContextId": 7},
            # The first piece of the page ends at element 3; the rest holds the closed root.
            "DOM.getDocument": {"root": {"children": [{"nodeType": 1, "backendNodeId": 3, "childNodeCount": self.elements}]}},
            "DOM.describeNode": {"node": {"nodeType": 1, "children": [{"nodeType": 1}] * (self.elements - 1), "shadowRoots": [
                {"shadowRootType": "user-agent", "backendNodeId": 1}, {"shadowRootType": "closed", "backendNodeId": 2}]}},
            "DOM.resolveNode": {"object": {"objectId": "closed-root"}},
            "Runtime.callFunctionOn": {"result": {"value": self.at_place}},
        }
        return answers.get(method, {})


async def _check(monkeypatch, page: Page, *boxes: dict | None) -> None:
    answers = list(boxes)

    async def run(args, _timeout):
        assert args == ("get", "box", "@e1")
        return CommandResult(0, json.dumps({"success": True, "data": answers.pop(0)}), "")

    monkeypatch.setattr(browser_editable_text, "CdpClient", lambda _endpoint, **_: page)
    await browser_editable_text.refuse_editable_text(run, "ws://page", "@e1")


async def test_plain_text_that_was_found_is_read(monkeypatch):
    await _check(monkeypatch, Page(elements=browser_editable_text._ELEMENT_LIMIT), BOX, BOX)
    await _check(monkeypatch, page := Page(), BOX, BOX)
    assert [params["backendNodeId"] for method, params in page.asked if method == "DOM.resolveNode"] == [2]
    asked = next(params for method, params in page.asked if method == "Runtime.callFunctionOn")
    assert asked["arguments"][-1] == {"objectId": "closed-root"}  # Chrome is asked to look inside it


@pytest.mark.parametrize("page, boxes", [
    (Page("refused"), (BOX, BOX)),
    (Page(False), (BOX, BOX)),
    (Page(None), (BOX, BOX)),
    (Page(), (None,)),
    (Page(), ({"x": 0, "y": 0, "width": 0, "height": 0},)),
    (Page(), (BOX, {**BOX, "y": 60})),
    (Page(broken="Page.getFrameTree"), (BOX, BOX)),
    (Page(broken="DOM.getDocument"), (BOX, BOX)),
    (Page(broken="DOM.describeNode"), (BOX, BOX)),
    (Page(silent="DOM.getDocument"), (BOX, BOX)),
    (Page(silent="Runtime.callFunctionOn"), (BOX, BOX)),
    (Page(elements=browser_editable_text._ELEMENT_LIMIT + 1), (BOX, BOX)),
    (Page(broken="DOM.resolveNode"), (BOX, BOX)),
    (Page(broken="Runtime.callFunctionOn"), (BOX, BOX)),
], ids=["editable", "not-found", "script-error", "no-box", "no-layout", "moved", "no-tree", "no-document", "no-piece", "silent-document",
        "silent-check", "too-many", "no-root", "failed-check"])
async def test_a_target_that_is_editable_or_cant_be_checked_is_refused(monkeypatch, page, boxes):
    if page.silent:
        monkeypatch.setattr(browser_editable_text, "COMMAND_TIMEOUT", 0.1)
    with pytest.raises(BrowserSessionError) as refused:
        await _check(monkeypatch, page, *boxes)
    assert str(refused.value) == browser_editable_text.EDITABLE_TEXT_REFUSED
