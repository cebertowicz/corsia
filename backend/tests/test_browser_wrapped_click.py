"""A native click on a link that wraps: it runs inside the page only when the middle of the link's outline is blank."""
import asyncio
import json

import pytest

from host_access import browser_dom_write, browser_wrapped_click
from host_access.browser_cli import CommandResult
from host_access.browser_dom_frames import FrameWalk
from host_access.browser_dom_hit import Located
from host_access.browser_session_state import BrowserSessionError

PAGE = "ws://page.test/devtools/page/1"
BOX = {"x": 48, "y": 34, "width": 100, "height": 40}
LINES = [{"x": 100, "y": 34, "width": 48, "height": 20}, {"x": 48, "y": 54, "width": 40, "height": 20}]
NATIVE = CommandResult(0, "native", "")


class Page:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        pass


class Owner:
    def __init__(self):
        self.ran, self.limits = [], []

    async def _run_admitted(self, _runtime, args, *, timeout, **_kwargs):
        self.ran.append(tuple(args))
        self.limits.append(timeout)
        return NATIVE, False


class Frame:
    session = object()
    frame_id = "child"


@pytest.fixture
def page(monkeypatch):
    """A page that holds a wrapped link, blank in the middle; each part can be changed by a test."""
    page = Page()
    found = Located(7, page)
    state = {"box": BOX, "lines": {None: LINES}, "frames": [], "found": found, "write": None, "written": []}

    async def read_box(_run, _selector):
        if isinstance(state["box"], Exception):
            raise state["box"]
        return state["box"]

    async def blank_centre_lines(_cdp, _box, frame_id=None):
        return state["lines"].get(frame_id, [])

    async def walk_frames(_page):
        return FrameWalk(state["frames"], 0)

    async def locate_target(_run, _page, _selector, *, by_line):
        assert by_line
        return state["found"]

    async def write_to(located, args):
        state["written"].append((located, tuple(args)))
        if state["write"]:
            raise state["write"]
        return "ok"

    monkeypatch.setattr(browser_wrapped_click, "CdpClient", lambda _endpoint: page)
    monkeypatch.setattr(browser_wrapped_click, "walk_frames", walk_frames)
    monkeypatch.setattr(browser_wrapped_click.browser_dom_hit, "read_box", read_box)
    monkeypatch.setattr(browser_wrapped_click.browser_dom_hit, "blank_centre_lines", blank_centre_lines)
    monkeypatch.setattr(browser_dom_write, "locate_target", locate_target)
    monkeypatch.setattr(browser_dom_write, "write_to", write_to)
    return state


async def _no_command(_args, _timeout):
    raise AssertionError("no other command is expected")


async def _click(owner, args=("click", "@e2"), endpoint=PAGE):
    return await browser_wrapped_click.click_or_run(owner, None, _no_command, endpoint, args, lease_id=None, timeout=5)


@pytest.mark.asyncio
@pytest.mark.parametrize("frame", [None, "child"])
async def test_a_click_on_a_wrapped_link_with_a_blank_middle_runs_in_the_page_and_not_natively(page, frame):
    page["lines"], page["frames"] = {frame: LINES}, [Frame()]
    owner = Owner()
    result, unfinished = await _click(owner)
    assert json.loads(result.stdout) == {"success": True, "data": {"clicked": "@e2"}}
    assert (result.returncode, unfinished, owner.ran) == (0, False, [])
    assert page["written"] == [(page["found"], ("click", "@e2"))]


@pytest.mark.asyncio
@pytest.mark.parametrize("change", [
    {"lines": {}},
    {"found": None},
    {"box": None},
    {"box": dict.fromkeys(BOX, 0)},
    {"box": BrowserSessionError("This page couldn't be checked")},
    {"box": OSError("no connection")},
    {"box": TimeoutError()},
], ids=["middle not blank", "not found", "no box", "empty box", "page not readable", "no connection", "no answer"])
async def test_any_other_click_runs_natively_once(page, change):
    page.update(change)
    owner = Owner()
    assert await _click(owner) == (NATIVE, False)
    assert owner.ran == [("click", "@e2")] and page["written"] == []


@pytest.mark.asyncio
@pytest.mark.parametrize(("args", "endpoint"), [
    (("fill", "@e2", "text"), PAGE), (("click", "@e2", "--new-tab"), PAGE), (("click", "@e2"), ""),
])
async def test_other_commands_and_a_click_without_a_page_endpoint_are_not_looked_at(page, args, endpoint):
    page["box"] = AssertionError("the page was read")
    owner = Owner()
    assert await _click(owner, args, endpoint) == (NATIVE, False)
    assert owner.ran == [args]


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [browser_dom_write.DomWriteRefused("page_error"), OSError("no connection"), TimeoutError()])
async def test_a_click_the_page_failed_on_is_reported_and_not_pressed_again(page, failure):
    page["write"] = failure
    owner = Owner()
    with pytest.raises(BrowserSessionError, match="may or may not have gone through"):
        await _click(owner)
    assert owner.ran == []


@pytest.mark.asyncio
async def test_the_native_click_gets_only_the_time_the_look_at_the_page_left(page, monkeypatch):
    async def slow(_run, _selector):
        await asyncio.sleep(0.05)
    monkeypatch.setattr(browser_wrapped_click.browser_dom_hit, "read_box", slow)
    owner = Owner()
    assert await _click(owner) == (NATIVE, False)
    assert 0 < owner.limits[0] <= 4.96


def _held_click(monkeypatch, statuses):
    """A click the page never answers, and what agent-browser says each time it is asked about an open box."""
    ended = []

    async def held(_located, _args):
        try:
            await asyncio.Event().wait()
        finally:
            ended.append(True)

    async def command(args, _timeout):
        assert args == ("dialog", "status")
        return CommandResult(0, statuses.pop(0) if len(statuses) > 1 else statuses[0], "")

    monkeypatch.setattr(browser_dom_write, "write_to", held)
    monkeypatch.setattr(browser_wrapped_click, "_BOX_CHECK_SECONDS", 0.01)
    return ended, command


NO_BOX, BOX_OPEN = (json.dumps({"success": True, "data": {"hasDialog": shown}}) for shown in (False, True))


@pytest.mark.asyncio
async def test_a_click_that_opens_a_box_answers_as_the_native_click_does_and_stops_waiting(page, monkeypatch):
    ended, command = _held_click(monkeypatch, [NO_BOX, "", BOX_OPEN])
    owner = Owner()
    result, _ = await browser_wrapped_click.click_or_run(
        owner, None, command, PAGE, ("click", "@e2"), lease_id=None, timeout=5)
    assert json.loads(result.stdout) == {"success": True, "data": {"clicked": "@e2", "dialogOpened": True}}
    assert owner.ran == [] and ended == [True]


@pytest.mark.asyncio
async def test_a_page_that_never_answers_the_click_ends_it_at_the_clicks_own_time_limit(page, monkeypatch):
    ended, command = _held_click(monkeypatch, [NO_BOX])
    owner = Owner()
    with pytest.raises(BrowserSessionError, match="may or may not have gone through"):
        await browser_wrapped_click.click_or_run(owner, None, command, PAGE, ("click", "@e2"), lease_id=None, timeout=0.05)
    assert owner.ran == [] and ended == [True]
