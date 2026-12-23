"""get text on a filled page: a target that can't be checked is refused (real pages: test_browser_native)."""
from __future__ import annotations

import json

import pytest

from host_access import browser_editable_text
from host_access.browser_cli import CommandResult
from host_access.browser_session_state import BrowserSessionError

BOX = {"x": 10, "y": 20, "width": 100, "height": 30}


class Page:
    """A page of one document whose elements at the target's place are `placed` (None: one touches an editable area)."""

    session_id = None

    def __init__(self, placed: int | None = 1, closed_root: bool = False, broken: str | None = None) -> None:
        self.placed, self.closed_root, self.broken, self.attached = placed, closed_root, broken, []

    async def __aenter__(self) -> Page:
        return self

    async def __aexit__(self, *_: object) -> None:
        return None

    async def call(self, method: str, **_: object) -> dict:
        if method == self.broken:
            raise BrowserSessionError("This page couldn't be checked")
        if method == "Runtime.callFunctionOn":
            return {"result": {"type": "string", "value": "refused"} if self.placed is None else
                    {"subtype": "array", "objectId": "list"}}
        return {
            "Page.getFrameTree": {"frameTree": {"frame": {"id": "main"}}},
            "Page.createIsolatedWorld": {"executionContextId": 7},
            "Runtime.getProperties": {"result": [
                *({"name": str(at), "value": {"objectId": f"element-{at}"}} for at in range(self.placed or 0)),
                {"name": "length", "value": {"value": self.placed}}]},
            "DOM.describeNode": {"node": {"shadowRoots": [{"shadowRootType": "closed"}] if self.closed_root else []}},
        }.get(method, {})


async def _check(monkeypatch, page: Page, *boxes: dict | None) -> None:
    answers = list(boxes)

    async def run(args, _timeout):
        assert args == ("get", "box", "@e1")
        return CommandResult(0, json.dumps({"success": True, "data": answers.pop(0)}), "")

    monkeypatch.setattr(browser_editable_text, "CdpClient", lambda _endpoint: page)
    await browser_editable_text.refuse_editable_text(run, "ws://page", "@e1")


async def test_plain_text_that_was_found_is_read(monkeypatch):
    await _check(monkeypatch, Page(), BOX, BOX)


@pytest.mark.parametrize("page, boxes", [
    (Page(placed=None), (BOX, BOX)),
    (Page(placed=0), (BOX, BOX)),
    (Page(closed_root=True), (BOX, BOX)),
    (Page(), (None,)),
    (Page(), ({"x": 0, "y": 0, "width": 0, "height": 0},)),
    (Page(), (BOX, {**BOX, "y": 60})),
    (Page(broken="Page.getFrameTree"), (BOX, BOX)),
    (Page(broken="Runtime.callFunctionOn"), (BOX, BOX)),
], ids=["editable", "not-found", "closed-root", "no-box", "no-layout", "moved", "no-tree", "no-answer"])
async def test_a_target_that_is_editable_or_cant_be_checked_is_refused(monkeypatch, page, boxes):
    with pytest.raises(BrowserSessionError) as refused:
        await _check(monkeypatch, page, *boxes)
    assert str(refused.value) == browser_editable_text.EDITABLE_TEXT_REFUSED
