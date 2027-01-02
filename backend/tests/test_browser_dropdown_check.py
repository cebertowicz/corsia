"""Whether a fill's target is a dropdown: told by the element found, or by what it holds when it can't be hit-tested."""
import json

import pytest

from host_access import browser_cli, browser_dom_write
from host_access.browser_dom_hit import Located, holds_options
from host_access.browser_session_state import BrowserSessionError, PageCrashed

OPTIONS = '<option value="a">Ay</option><option value="b">Bee</option>'


class Page:
    """The page connection: every node it is asked about has this name."""

    def __init__(self, name):
        self.name = name

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        pass

    async def call(self, method, **_params):
        return {"node": {"nodeName": self.name}} if method == "DOM.describeNode" else {}


@pytest.fixture
def ask(monkeypatch):
    async def asked(*, found=None, fails=None, markup="", result=None):
        commands = []

        async def locate(_run, page, _selector):
            if fails is not None:
                raise fails
            return (Located(5, page), "covered", None) if found else (None, "covered", "DIV")

        async def run(args, _timeout):
            commands.append(tuple(args))
            return result or browser_cli.CommandResult(0, json.dumps({"success": True, "data": {"html": markup}}), "")

        monkeypatch.setattr(browser_dom_write, "CdpClient", lambda _endpoint: Page(found))
        monkeypatch.setattr(browser_dom_write, "_locate", locate)
        return await browser_dom_write.is_dropdown(run, "ws://page.test", "@e1"), commands

    return asked


@pytest.mark.asyncio
async def test_a_dropdown_that_is_found_is_told_by_its_name(ask):
    assert await ask(found="SELECT") == (True, [])


@pytest.mark.asyncio
@pytest.mark.parametrize("markup, dropdown", [(OPTIONS, True), ("", False)], ids=["cover of the same size", "text field"])
async def test_anything_else_found_is_told_by_what_the_target_holds(ask, markup, dropdown):
    assert await ask(found="DIV", markup=markup) == (dropdown, [("get", "html", "@e1")])


@pytest.mark.asyncio
@pytest.mark.parametrize("fails", [None, BrowserSessionError("This page couldn't be checked")], ids=["covered", "not checked"])
@pytest.mark.parametrize("markup, dropdown", [(OPTIONS, True), ("", False)], ids=["options", "nothing"])
async def test_one_that_is_not_found_is_told_by_what_it_holds(ask, fails, markup, dropdown):
    assert await ask(fails=fails, markup=markup) == (dropdown, [("get", "html", "@e1")])


@pytest.mark.asyncio
async def test_a_target_that_is_not_on_the_page_is_left_to_the_fill_to_report(ask):
    missing = browser_cli.CommandResult(1, json.dumps({"success": False, "error": "Element not found"}), "")
    assert (await ask(result=missing))[0] is False


@pytest.mark.asyncio
async def test_a_read_with_no_answer_fails_the_fill(ask):
    with pytest.raises(BrowserSessionError, match="busy with an earlier command"):
        await ask(result=browser_cli.CommandResult(1, "", "", timed_out=True))


@pytest.mark.asyncio
async def test_a_crashed_page_fails_the_fill(ask):
    with pytest.raises(PageCrashed):
        await ask(fails=PageCrashed("The page crashed"), markup=OPTIONS)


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
    assert holds_options(markup) is own
