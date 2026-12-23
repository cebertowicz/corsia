"""get text on a filled page: a target that can't be checked is refused (real pages: test_browser_native)."""
from __future__ import annotations

import asyncio
import json
import logging
from functools import partial
from types import SimpleNamespace

import pytest

from host_access import browser_editable_text, browser_session_commands
from host_access.browser_cli import CommandCancelled, CommandResult
from host_access.browser_session_state import BrowserSessionError

BOX = {"x": 10, "y": 20, "width": 100, "height": 30}


class Page:
    """A page of one document with a closed shadow root. `at_place` is what Chrome answers about the target's place."""

    session_id = None

    def __init__(self, at_place: object = "plain", broken: str | None = None, silent: str | None = None,
                 attaches: dict | None = None) -> None:
        self.at_place, self.broken, self.silent, self.attaches = at_place, broken, silent, attaches
        self.attached: list[dict] = []
        self.asked: list[tuple[str, dict]] = []

    async def __aenter__(self) -> Page:
        return self

    async def __aexit__(self, *_: object) -> None:
        return None

    async def call(self, method: str, **params: object) -> dict:
        self.asked.append((method, params))
        if method == self.broken:
            raise BrowserSessionError("SECRET page text")
        if method == self.silent:
            await asyncio.Event().wait()
        if method == "Runtime.callFunctionOn" and self.attaches:  # a frame that turns up while the page is being read
            self.attached.append(self.attaches)
        answers: dict[str, dict] = {
            "Page.getFrameTree": {"frameTree": {"frame": {"id": "main"}}},
            "Page.createIsolatedWorld": {"executionContextId": 7},
            # The first piece of the page ends at element 3; the rest holds the closed root.
            "DOM.getDocument": {"root": {"children": [{"nodeType": 1, "backendNodeId": 3, "childNodeCount": 1}]}},
            "DOM.describeNode": {"node": {"nodeType": 1, "shadowRoots": [
                {"shadowRootType": "user-agent", "backendNodeId": 1}, {"shadowRootType": "closed", "backendNodeId": 2}]}},
            "DOM.resolveNode": {"object": {"objectId": "closed-root"}},
            "Runtime.callFunctionOn": {"result": {"value": self.at_place}},
        }
        return answers.get(method, {})


async def _check(monkeypatch, page: Page, *boxes: dict | None, args: tuple[str, ...] = ("get", "text", "@e1"),
                 timeout: float = 30) -> float:
    answers = list(boxes)

    async def run(asked, _timeout):
        assert asked == ("get", "box", "@e1")
        return CommandResult(0, json.dumps({"success": True, "data": answers.pop(0)}), "")

    monkeypatch.setattr(browser_editable_text, "CdpClient", lambda _endpoint, **_: page)
    return await browser_editable_text.time_for_read("thread-1", run, "ws://page", args, timeout)


async def test_plain_text_that_was_found_is_read_in_the_time_that_is_left(monkeypatch):
    clock = iter((100.0, 112.0))
    # Only this module's clock: the event loop reads the real one.
    monkeypatch.setattr(browser_editable_text, "time", SimpleNamespace(monotonic=lambda: next(clock)))
    assert await _check(monkeypatch, page := Page(), BOX, BOX) == 18
    assert [params["backendNodeId"] for method, params in page.asked if method == "DOM.resolveNode"] == [2]
    asked = next(params for method, params in page.asked if method == "Runtime.callFunctionOn")
    assert asked["arguments"][-1] == {"objectId": "closed-root"}  # Chrome is asked to look inside it


async def test_another_command_is_not_checked_and_keeps_its_time(monkeypatch):
    for args in (("get", "title"), ("get", "text"), ("snapshot",)):
        assert await _check(monkeypatch, page := Page("editable"), args=args) == 30
        assert not page.asked


async def test_an_editable_target_is_refused_without_a_warning(monkeypatch, caplog):
    with pytest.raises(BrowserSessionError) as refused:
        await _check(monkeypatch, Page("editable"), BOX, BOX)
    assert str(refused.value) == browser_editable_text.EDITABLE_TEXT_REFUSED
    assert not caplog.records


@pytest.mark.parametrize("page, boxes", [
    (Page("nothing"), (BOX, BOX)),
    (Page(), (None,)),
    (Page(), ({"x": 0, "y": 0, "width": 0, "height": 0},)),
    (Page(), (BOX, {**BOX, "y": 60})),
], ids=["not-found", "no-box", "no-layout", "moved"])
async def test_a_target_that_isnt_there_is_refused_as_unchecked_without_a_warning(monkeypatch, caplog, page, boxes):
    with pytest.raises(BrowserSessionError) as refused:
        await _check(monkeypatch, page, *boxes)
    assert str(refused.value) == browser_editable_text.TEXT_UNCHECKED
    assert not caplog.records


@pytest.mark.parametrize("page, kind", [
    (Page(None), "BrowserSessionError"),
    (Page(broken="Page.getFrameTree"), "BrowserSessionError"),
    (Page(broken="DOM.getDocument"), "BrowserSessionError"),
    (Page(broken="DOM.describeNode"), "BrowserSessionError"),
    (Page(broken="DOM.resolveNode"), "BrowserSessionError"),
    (Page(broken="Runtime.callFunctionOn"), "BrowserSessionError"),
    (Page(silent="DOM.getDocument"), "TimeoutError"),
    (Page(silent="Runtime.callFunctionOn"), "TimeoutError"),
    (Page(attaches={"sessionId": "late", "targetInfo": {"type": "iframe"}}), "BrowserSessionError"),
    (Page(attaches={"sessionId": "late", "targetInfo": None}), "BrowserSessionError"),
], ids=["script-error", "no-tree", "no-document", "no-piece", "no-root", "failed-check", "silent-document", "silent-check",
        "late-frame", "unknown-target"])
async def test_a_check_that_fails_is_refused_and_logged_by_kind_only(monkeypatch, caplog, page, kind):
    with caplog.at_level(logging.WARNING), pytest.raises(BrowserSessionError) as refused:
        await _check(monkeypatch, page, BOX, BOX, timeout=0.1 if page.silent else 30)
    assert str(refused.value) == browser_editable_text.TEXT_UNCHECKED
    assert [record.getMessage() for record in caplog.records] == [f"browser get text check failed for thread thread-1: {kind}"]


async def test_time_that_runs_out_during_the_checks_own_command_is_refused_as_unchecked(monkeypatch, caplog):
    class Held:
        async def _run_admitted(self, *_args, **_kwargs):
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                raise CommandCancelled(CommandResult(-1, "", "")) from None

    monkeypatch.setattr(browser_editable_text, "CdpClient", lambda _endpoint, **_: Page())
    command = partial(browser_session_commands._command, Held(), None, None)
    with caplog.at_level(logging.WARNING), pytest.raises(BrowserSessionError) as refused:
        await browser_editable_text.time_for_read("thread-1", command, "ws://page", ("get", "text", "@e1"), 0.05)
    assert str(refused.value) == browser_editable_text.TEXT_UNCHECKED
    assert [record.getMessage() for record in caplog.records] == ["browser get text check failed for thread thread-1: TimeoutError"]
