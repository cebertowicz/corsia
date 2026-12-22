"""browser_wait and browser_fill's saved fills say when they failed, whatever their first word.

A timed-out wait and a saved login or item that wasn't filled are plain sentences, so the prefix rule read
them as done (corsia#4149). The pages, browser sessions and approvals are the fill executor tests' own.

Some saved-fill lines stay done on purpose. A failed call's first line shows in the chat, so a line that names a
username or lists what may be used is left as it was, and so is a refused request to approve a saved login. A line
that says the person declined, or says to stop, is failed unless it names the username. The tests named
"stays_done" pin the lines left as they were; change them only on purpose.
"""

from __future__ import annotations

import pytest

from host_access import browser_control, browser_item_fill as item_fill, browser_login_fill as fill
from host_access.browser_cli import WAIT_TIMED_OUT
from host_access.browser_session_state import BrowserSessionError
from infra import saved_fill_identity, state
from infra.database import write_transaction
from infra.tool_result_errors import is_error_result, reported_failure
import test_browser_item_fill as items
import test_browser_login_fill as logins
from test_browser_item_fill import world as item_world  # noqa: F401 - the fixture
from test_browser_login_fill import world as login_world  # noqa: F401 - the fixture
from tools import browser_runtime, browser_saved_login
from tools.browser_actions import BrowserFillTool, BrowserWaitTool
from tools.registry import ToolRegistry

pytestmark = pytest.mark.asyncio

_HINT = "Analyze the error above"
_HANDED = {"not_clean", "get_form", "rejected"}  # the person gets the sign-in, so the call isn't a failure
_NAMES_USER = {"no_field", "uncertain"}  # these lines name the username
_LOGIN = {"site": logins.SITE, "username": logins.USER}


def _failed(text: str) -> str:
    assert reported_failure(text) is True and is_error_result(text)
    return str(text)


def _done(text: str) -> str:
    assert not is_error_result(text) and _HINT not in text
    return str(text)


async def _login(world, monkeypatch, status: str) -> str:
    async def ended(*_args):
        return status

    monkeypatch.setattr(fill, "_fill", ended)
    return await fill.fill_saved_login(logins.THREAD, world.login_id)


@pytest.fixture
def agent_gets(monkeypatch):
    """browser_fill's result as an agent gets it: through the registry, which adds the hint to a failed call."""
    async def same(result, _name, _params):
        return result

    monkeypatch.setattr("tools.registry.remind_current_turn", same)
    registry = ToolRegistry()
    registry.register(BrowserFillTool())

    async def call(thread_id: str, **arguments) -> str:
        with write_transaction(None, scope="test_typed_failure_thread") as db:
            db.execute("INSERT OR IGNORE INTO threads (id,user_id,title,created_at,updated_at) VALUES (?,?,?,?,?)",
                       (thread_id, "person", "Agent", "t", "t"))
        token = state._current_thread_id.set(thread_id)
        try:
            return await registry.execute("browser_fill", arguments)
        finally:
            state._current_thread_id.reset(token)

    return call


@pytest.fixture
def left_login(login_world, monkeypatch, agent_gets):  # noqa: F811
    """A saved-login fill that ends in the given status, as an agent gets it."""
    async def ends(status: str) -> str:
        async def ended(*_args):
            return status

        monkeypatch.setattr(fill, "_fill", ended)
        monkeypatch.setattr(fill, "login_named", lambda *_args: login_world.login_id)
        return await agent_gets(logins.THREAD, saved_login=_LOGIN)

    return ends


@pytest.fixture
def waits(isolated_db, monkeypatch):
    """browser_wait on a browser that answers with the given text."""
    async def wait(answer: str) -> str:
        async def run_browser(*_args, **_kwargs):
            return answer

        monkeypatch.setattr(browser_runtime, "_check_installed", lambda: None)
        monkeypatch.setattr(browser_runtime.PROCESS_OWNER, "run_browser", run_browser)
        return await BrowserWaitTool().execute(target="#ready", _thread_id="t")

    return wait


@pytest.mark.parametrize("note", ["", "\n" + browser_control.STEP_NOT_RECORDED])
async def test_a_timed_out_wait_is_failed_with_or_without_a_note(waits, note):
    assert _failed(await waits(WAIT_TIMED_OUT + note)) == WAIT_TIMED_OUT + note


async def test_a_finished_wait_is_done(waits):
    _done(await waits('{"waited": "selector", "selector": "#ready"}'))


@pytest.mark.parametrize("status", sorted(set(fill.REFUSED) - _HANDED - _NAMES_USER))
async def test_a_saved_login_that_wasnt_filled_and_sent_is_failed(login_world, monkeypatch, status):  # noqa: F811
    text = _failed(await _login(login_world, monkeypatch, status))
    assert text == fill.REFUSED[status].format(site=logins.SITE, username=logins.USER)


@pytest.mark.parametrize("status", ["signed_in", "unknown"])
async def test_a_saved_login_that_was_filled_and_sent_is_done(login_world, monkeypatch, status):  # noqa: F811
    _done(await _login(login_world, monkeypatch, status))


@pytest.mark.parametrize("status", sorted(_NAMES_USER))
async def test_a_login_line_that_names_the_username_stays_done_with_no_hint(left_login, status):
    text = _done(await left_login(status))
    assert text == fill.REFUSED[status].format(site=logins.SITE, username=logins.USER) and logins.USER in text


@pytest.mark.parametrize("status", sorted(_HANDED))
async def test_a_sign_in_given_to_the_person_is_done(left_login, status):
    assert browser_control.PERSON_STEP in _done(await left_login(status))


@pytest.mark.parametrize("declined", [browser_control.PERSON_STEP_DECLINED, browser_control.PASSWORD_DECLINED])
@pytest.mark.parametrize("status", sorted(fill._PERSON_SIGNS_IN))
async def test_a_sign_in_the_person_declined_is_failed_and_names_no_username(login_world, left_login, status, declined):  # noqa: F811
    login_world.owner.declare = BrowserSessionError(declined)
    text = _failed(await left_login(status))
    assert text == f"{fill._PERSON_SIGNS_IN[status].format(site=logins.SITE)} {declined}"
    assert logins.USER not in text and _HINT not in text


@pytest.mark.parametrize("declined", [browser_control.PERSON_STEP_DECLINED, browser_control.PASSWORD_DECLINED])
async def test_a_declined_sign_in_whose_line_names_the_username_stays_done_with_no_hint(login_world, left_login, declined):  # noqa: F811
    login_world.owner.declare = BrowserSessionError(declined)
    text = _done(await left_login("rejected"))
    assert text.endswith(declined) and logins.USER in text


@pytest.mark.parametrize("status", sorted(_HANDED))
@pytest.mark.parametrize("unrecorded", [BrowserSessionError(browser_control.PASSWORD_PAGE_UNRECORDED), RuntimeError("down")])
async def test_a_sign_in_that_may_not_have_reached_the_person_is_failed(login_world, left_login, status, unrecorded):  # noqa: F811
    login_world.owner.declare = unrecorded
    assert _failed(await left_login(status)) == browser_control.DECLARATION_NOT_RECORDED


async def test_an_out_of_date_login_stays_done_with_no_hint_unless_its_step_wasnt_recorded(
        login_world, monkeypatch, agent_gets):  # noqa: F811
    login_world.grants = [False]
    monkeypatch.setattr(fill, "login_named", lambda *_args: login_world.login_id)
    refusal = saved_fill_identity._OUT_OF_DATE.format(site=logins.SITE, username=logins.USER)

    def request(*_args, **_kwargs):
        raise fill.saved_login_fills.FillApprovalError(refusal)

    monkeypatch.setattr(fill.saved_login_fills, "request_fill", request)
    assert _done(await agent_gets(logins.THREAD, saved_login=_LOGIN)) == refusal  # updated since the request read it
    fill.saved_logins.mark_out_of_date(login_world.login_id)
    login_world.owner.declare = BrowserSessionError(browser_control.PERSON_STEP_DECLINED)
    text = _done(await agent_gets(logins.THREAD, saved_login=_LOGIN))
    assert text == f"{refusal} {browser_control.PERSON_STEP_DECLINED}"
    login_world.owner.declare = RuntimeError("down")
    assert _failed(await agent_gets(logins.THREAD, saved_login=_LOGIN)) == browser_control.DECLARATION_NOT_RECORDED


async def test_a_no_match_that_lists_usernames_or_items_stays_done_with_no_hint(item_world, monkeypatch, agent_gets):  # noqa: F811
    async def on_page(_thread_id):
        return logins.SITE

    monkeypatch.setattr(browser_saved_login, "_page_url", on_page)
    monkeypatch.setattr(fill, "usable_usernames", lambda *_args: ["one", "two"])
    text = _done(await agent_gets(items.THREAD, saved_login={"site": logins.SITE, "username": "nobody"}))
    assert text == browser_saved_login.NO_MATCH + browser_saved_login.ON_PAGE.format(site=logins.SITE, usernames="one, two")
    text = _done(await agent_gets(items.THREAD, selector="@e5", saved_item="nothing"))
    assert text.startswith("No saved item has that name.") and f'{items.NAME} ("{items.LABEL}")' in text


async def test_asking_the_person_is_done_and_a_request_that_cant_be_made_is_failed(
        login_world, monkeypatch):  # noqa: F811
    login_world.grants = [False]
    refusals: list[Exception] = []

    def request(*_args, **_kwargs):
        if refusals:
            raise refusals[0]

    monkeypatch.setattr(fill.saved_login_fills, "request_fill", request)
    assert _done(await fill.fill_saved_login(logins.THREAD, login_world.login_id)).startswith("The person has been asked")
    refusals[:] = [fill.saved_login_fills.FillApprovalNotTheirs("No.")]
    assert _failed(await fill.fill_saved_login(logins.THREAD, login_world.login_id)) == "No."


async def test_a_saved_login_with_no_browser_or_no_longer_saved_is_failed(login_world, monkeypatch):  # noqa: F811
    assert _failed(await fill.fill_saved_login(logins.THREAD, "gone")) == fill.REFUSED["gone"]

    async def no_session(*_args, **_kwargs):
        raise BrowserSessionError("none")

    monkeypatch.setattr(login_world.owner, "_admit", no_session)
    assert _failed(await fill.fill_saved_login(logins.THREAD, login_world.login_id)) == fill.NO_BROWSER


@pytest.mark.parametrize("status", sorted(item_fill.LINES))
async def test_a_saved_item_is_done_only_when_it_was_filled(item_world, monkeypatch, status):  # noqa: F811
    async def ended(*_args):
        return status

    items._grant()
    monkeypatch.setattr(item_fill, "_put", ended)
    text = await item_fill.fill_saved_item(items.THREAD, items.NAME, "@e5")
    assert (_done if status == "typed" else _failed)(text) == items._line(status)


async def test_a_saved_item_asks_first_and_fails_with_no_browser_or_no_item(item_world):  # noqa: F811
    assert _done(await item_fill.fill_saved_item(items.THREAD, items.NAME, "@e5")).startswith("The person has been asked")
    assert _failed(await item_fill.fill_saved_item(items.THREAD, "gone", "@e5")) == item_fill.GONE
    item_world.owner.admit = BrowserSessionError("none")
    assert _failed(await item_fill.fill_saved_item(items.THREAD, items.NAME, "@e5")) == fill.NO_BROWSER


@pytest.mark.parametrize("status", ["uncertain", "unsubmitted"])
async def test_a_failure_after_the_saved_password_was_typed_never_shows_it(login_world, monkeypatch, status):  # noqa: F811
    async def typing(_cdp, _form, _username, value):
        login_world.typed.append(value)
        if status == "uncertain":
            raise RuntimeError(f"the page kept {value}")
        return "typed"

    async def not_sent(_cdp, _form):
        return f"kept {login_world.sentinel}"

    monkeypatch.setattr(fill.page, "type_values", typing)
    monkeypatch.setattr(fill.page, "submit", not_sent)
    text = await fill.fill_saved_login(logins.THREAD, login_world.login_id)
    (_done if status == "uncertain" else _failed)(text)
    assert login_world.typed == [login_world.sentinel] and login_world.sentinel not in text
    assert text == fill.REFUSED[status].format(site=logins.SITE, username=logins.USER)


async def test_a_failure_after_the_saved_item_was_filled_never_shows_its_value(item_world, monkeypatch):  # noqa: F811
    filled = []

    async def filled_then_broke(_cdp, _field, value):
        filled.append(value)
        raise RuntimeError(f"the page kept {value}")

    items._grant()
    monkeypatch.setattr(item_fill.page, "fill_item", filled_then_broke)
    text = _failed(await item_fill.fill_saved_item(items.THREAD, items.NAME, "@e5"))
    assert filled == [item_world.sentinel] and item_world.sentinel not in text
    assert text == items._line("uncertain")


async def test_a_name_that_matches_nothing_with_nothing_to_list_is_failed(item_world, monkeypatch, agent_gets):  # noqa: F811
    pages = {None: browser_saved_login.NO_PAGE, browser_saved_login.READ_NO_SITE: browser_saved_login.NO_ONE_SITE,
             logins.SITE: browser_saved_login.NONE_ON_PAGE.format(site=logins.SITE)}
    monkeypatch.setattr(fill, "usable_usernames", lambda *_args: [])
    for url, why in pages.items():
        async def page_url(_thread_id, url=url):
            return url

        monkeypatch.setattr(browser_saved_login, "_page_url", page_url)
        text = _failed(await agent_gets(items.THREAD, saved_login={"site": logins.SITE, "username": "nobody"}))
        assert text.startswith(browser_saved_login.NO_MATCH + why) and _HINT not in text
    monkeypatch.setattr(browser_saved_login.saved_items, "list_items", lambda: [])
    text = _failed(await agent_gets(items.THREAD, selector="@e5", saved_item="nothing"))
    assert text.startswith(browser_saved_login.NO_ITEMS)
