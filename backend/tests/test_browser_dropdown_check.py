"""Whether a fill's target is a dropdown: told by the options it holds, else by the element at its place."""
import json
import threading

import pytest

from host_access import browser_cli, browser_dom_hit, browser_dom_write
from host_access.browser_session_state import BrowserSessionError, PageCrashed

OPTIONS = '<option value="a">Ay</option><option value="b">Bee</option>'
READ = ("get", "html", "@e1")
BOX = {"x": 1, "y": 1, "width": 9, "height": 9}


class Page:
    """The page connection: the element at the target's place has this name, or asking fails with this error."""

    def __init__(self, at_place):
        self.at_place = at_place

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        pass

    async def call(self, method, **_params):
        if isinstance(self.at_place, Exception):
            raise self.at_place
        return {"node": {"nodeName": self.at_place}} if method == "DOM.describeNode" else {}


@pytest.fixture
def ask(monkeypatch):
    async def asked(*, markup="", at_place=None, answer=None):
        commands = []

        async def node(_page, _box):
            return 5 if at_place else None

        async def same(*_args):
            return True

        async def run(args, _timeout):
            commands.append(tuple(args))
            if isinstance(answer, Exception):
                raise answer
            data = {"html": markup} if args[1] == "html" else BOX
            return answer or browser_cli.CommandResult(0, json.dumps({"success": True, "data": data}), "")

        monkeypatch.setattr(browser_dom_write, "CdpClient", lambda _endpoint: Page(at_place))
        monkeypatch.setattr(browser_dom_write, "_in_viewport", lambda *_args: True)
        monkeypatch.setattr(browser_dom_write, "_node_at_centre", node)
        monkeypatch.setattr(browser_dom_write, "_box_matches", same)
        try:
            return await browser_dom_write.is_dropdown(run, "ws://page.test", "@e1"), commands
        except BrowserSessionError as exc:
            return exc, commands

    return asked


@pytest.mark.asyncio
async def test_a_target_with_options_is_a_dropdown_whatever_is_at_its_place(ask):
    assert await ask(markup=OPTIONS, at_place="DIV") == (True, [READ])


@pytest.mark.asyncio
@pytest.mark.parametrize("at_place, dropdown", [
    ("SELECT", True), ("INPUT", False), (None, False), (BrowserSessionError("This page couldn't be checked"), False),
    (PageCrashed("The page crashed"), False)], ids=["empty dropdown", "text field", "covered", "not checked", "crashed"])
async def test_one_without_options_is_told_by_the_element_at_its_place(ask, at_place, dropdown):
    assert (await ask(at_place=at_place))[0] is dropdown


@pytest.mark.asyncio
@pytest.mark.parametrize("answer", [
    browser_cli.CommandResult(1, json.dumps({"success": False, "error": "Element not found"}), ""),
    browser_cli.CommandResult(0, json.dumps({"success": True, "data": {}}), "")], ids=["failed", "no markup"])
async def test_a_target_that_cant_be_read_fails_the_fill_before_it_acts(ask, answer):
    error, commands = await ask(at_place="SELECT", answer=answer)
    assert str(error).startswith("That target couldn't be read, so nothing was filled.")
    assert (error.may_have_run, commands) == (False, [READ])


@pytest.mark.asyncio
async def test_a_busy_browser_ends_the_check_at_once(ask):
    busy = BrowserSessionError(browser_cli.BROWSER_BUSY)
    assert await ask(answer=busy) == (busy, [READ])
    assert not busy.may_have_run


@pytest.mark.asyncio
async def test_what_the_target_holds_is_read_through_off_the_event_loop(ask, monkeypatch):
    threads, own = [], browser_dom_hit.own_options
    monkeypatch.setattr(browser_dom_hit, "own_options", lambda markup: threads.append(threading.current_thread()) or own(markup))
    assert (await ask(markup=OPTIONS))[0] is True
    assert threads and threading.current_thread() not in threads


@pytest.mark.parametrize("markup, own", [
    (OPTIONS, True),
    (f'<optgroup label="G">{OPTIONS}</optgroup>', True),
    (f"<!-- c --><button><selectedcontent>Ay</selectedcontent></button><hr>{OPTIONS}", True),
    ("", False),
    ("old <b>text</b>", False),
    ("&lt;option&gt;typed", False),
    (f"<p>one</p><select>{OPTIONS}</select>", False),
    (f"<datalist>{OPTIONS}</datalist><p>two</p>", False),
    (f"<select>{OPTIONS}</select>{OPTIONS}", True),
])
def test_only_options_outside_an_inner_dropdown_count(markup, own):
    assert browser_dom_hit.own_options(markup) is own
