"""browser_wait and browser_fill's saved fills say when they failed, whatever their first word.

A timed-out wait and a saved login or item that wasn't filled are plain sentences, so the prefix rule read
them as done (corsia#4149). The pages, browser sessions and approvals are the fill executor tests' own.

A failed call's first line shows in the chat, so it names no username and lists no usernames or items: those are on the
second line. A sign-in the person was given keeps its one line, username included, and reads done.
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
_LOGIN = {"site": logins.SITE, "username": logins.USER}
FILLS = fill.saved_login_fills
_OUT_OF_DATE = saved_fill_identity._OUT_OF_DATE.format(site=logins.SITE, username=logins.USER)
# Every other refusal an approval request can raise; none names the username.
_REFUSALS = [
    FILLS.FillDurationError(saved_fill_identity.DURATION_REFUSAL),
    FILLS.FillApprovalError(saved_fill_identity._NO_THREAD),
    FILLS.FillApprovalError(saved_fill_identity._OTHER_THREAD),
    FILLS.FillApprovalError(fill.saved_logins._NO_LOGIN),
    FILLS.FillApprovalNotTheirs(saved_fill_identity._NOT_THEIRS),
    FILLS.FillApprovalNotFound(FILLS._NO_REQUEST),
    FILLS.FillApprovalError(FILLS._NOT_CURRENT),
]


def _failed(text: str) -> str:
    assert reported_failure(text) is True and is_error_result(text)
    return str(text)


def _failed_lines(text: str) -> list[str]:
    """A failed call's two lines; the first, which the chat shows, names no username, and neither adds the hint."""
    lines = _failed(text).split("\n")
    assert len(lines) == 2 and logins.USER not in lines[0] and _HINT not in text
    return lines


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


@pytest.mark.parametrize("status", sorted(set(fill.REFUSED) - _HANDED))
async def test_a_saved_login_that_wasnt_filled_and_sent_is_failed(login_world, monkeypatch, status):  # noqa: F811
    text = _failed(await _login(login_world, monkeypatch, status))
    assert text == fill.REFUSED[status].format(site=logins.SITE, username=logins.USER)


@pytest.mark.parametrize("status", ["signed_in", "unknown"])
async def test_a_saved_login_that_was_filled_and_sent_is_done(login_world, monkeypatch, status):  # noqa: F811
    _done(await _login(login_world, monkeypatch, status))


@pytest.mark.parametrize(("status", "first", "second"), [
    ("no_field", "The saved login for {site} wasn't filled: this page doesn't show exactly one password field.",
     "If it asks for the username first, enter {username}, go on to the password page and try again."),
    ("uncertain", "The saved login for {site} may have been typed into the page, and its form may have been sent: "
     "the page didn't respond as expected.", "Username: {username}. Take a snapshot to see where the page is."),
])
async def test_a_login_line_that_needs_the_username_fails_with_it_on_the_second_line(left_login, status, first, second):
    assert _failed_lines(await left_login(status)) == [
        first.format(site=logins.SITE), second.format(username=logins.USER)]


@pytest.mark.parametrize("status", sorted(fill.REFUSED))
async def test_no_failed_login_line_names_the_username_first(status):
    assert "{username}" not in fill.REFUSED[status].split("\n")[0]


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
async def test_a_rejected_login_whose_sign_in_the_person_declined_is_failed(login_world, left_login, declined):  # noqa: F811
    login_world.owner.declare = BrowserSessionError(declined)
    assert _failed_lines(await left_login("rejected")) == [
        f"The saved login for {logins.SITE} didn't work, so it's now marked out of date.",
        f"Username: {logins.USER}. {declined}"]


@pytest.mark.parametrize("status", sorted(_HANDED))
@pytest.mark.parametrize("unrecorded", [BrowserSessionError(browser_control.PASSWORD_PAGE_UNRECORDED), RuntimeError("down")])
async def test_a_sign_in_that_may_not_have_reached_the_person_is_failed(login_world, left_login, status, unrecorded):  # noqa: F811
    login_world.owner.declare = unrecorded
    assert _failed(await left_login(status)) == browser_control.DECLARATION_NOT_RECORDED


@pytest.fixture
def asks(login_world, monkeypatch, agent_gets):  # noqa: F811
    """A saved-login fill with no live approval, as an agent gets it; `request` stands in for the approval request."""
    login_world.grants = [False]
    monkeypatch.setattr(fill, "login_named", lambda *_args: login_world.login_id)

    async def ask(request=None) -> str:
        if request is not None:
            monkeypatch.setattr(FILLS, "request_fill", request)
        return await agent_gets(logins.THREAD, saved_login=_LOGIN)

    return ask


@pytest.mark.parametrize("declined", [browser_control.PERSON_STEP_DECLINED, browser_control.PASSWORD_DECLINED])
async def test_an_out_of_date_login_is_done_only_when_the_person_has_the_sign_in(login_world, asks, declined):  # noqa: F811
    fill.saved_logins.mark_out_of_date(login_world.login_id)
    assert _done(await asks()).startswith(f"{_OUT_OF_DATE} {browser_control.PERSON_STEP}")
    login_world.owner.declare = BrowserSessionError(declined)
    assert _failed_lines(await asks()) == [
        f"The saved login for {logins.SITE} is out of date.", f"Username: {logins.USER}. {declined}"]
    login_world.owner.declare = RuntimeError("down")
    assert _failed(await asks()) == browser_control.DECLARATION_NOT_RECORDED


@pytest.mark.parametrize("since", ["deleted", "updated"])
async def test_a_login_that_changes_after_its_out_of_date_refusal_is_failed_and_says_so(
        login_world, asks, since):  # noqa: F811
    fill.saved_logins.mark_out_of_date(login_world.login_id)
    real = FILLS.request_fill

    def request(*args, **kwargs):
        try:
            return real(*args, **kwargs)
        except saved_fill_identity.FillLoginOutOfDate:
            if since == "deleted":
                fill.saved_logins.delete_login(login_world.login_id)
            else:
                with write_transaction(None, scope="test_login_updated") as db:
                    db.execute("UPDATE saved_logins SET status = ? WHERE id = ?",
                               (fill.saved_logins.STATUS_OK, login_world.login_id))
            raise

    assert _failed_lines(await asks(request)) == [
        f"The saved login for {logins.SITE} was out of date when you asked, and has changed since.",
        f"Username: {logins.USER}. Try again."]
    assert not login_world.owner.declared


@pytest.mark.parametrize("deleted", [False, True])
@pytest.mark.parametrize("refusal", _REFUSALS, ids=lambda refusal: str(refusal)[:30])
async def test_every_other_refused_approval_request_is_failed(login_world, asks, refusal, deleted):  # noqa: F811
    def request(*_args, **_kwargs):
        if deleted:
            fill.saved_logins.delete_login(login_world.login_id)
        raise refusal

    text = _failed(await asks(request))
    assert text == str(refusal) and logins.USER not in text and _HINT not in text


async def test_a_refused_request_whose_login_went_out_of_date_still_gives_the_person_the_sign_in(login_world, asks):  # noqa: F811
    def request(*_args, **_kwargs):
        fill.saved_logins.mark_out_of_date(login_world.login_id)
        raise FILLS.FillApprovalError(FILLS._NOT_CURRENT)

    assert _done(await asks(request)).startswith(f"{FILLS._NOT_CURRENT} {browser_control.PERSON_STEP}")
    login_world.owner.declare = BrowserSessionError(browser_control.PERSON_STEP_DECLINED)
    text = _failed(await asks(request))
    assert text == f"{FILLS._NOT_CURRENT} {browser_control.PERSON_STEP_DECLINED}" and logins.USER not in text


async def test_a_no_match_is_failed_with_what_the_agent_may_use_on_the_second_line(item_world, monkeypatch, agent_gets):  # noqa: F811
    async def on_page(_thread_id):
        return logins.SITE

    monkeypatch.setattr(browser_saved_login, "_page_url", on_page)
    monkeypatch.setattr(fill, "usable_usernames", lambda *_args: ["one", "two"])
    assert _failed_lines(await agent_gets(items.THREAD, saved_login={"site": logins.SITE, "username": "nobody"})) == [
        "No saved login you may use matches that site and username.",
        f"Saved logins you may use on this page, with site {logins.SITE}: one, two."]
    first, second = _failed_lines(await agent_gets(items.THREAD, selector="@e5", saved_item="nothing"))
    assert first == "No saved item has that name." and second.startswith("Saved items you may ask for: ")
    assert f'{items.NAME} ("{items.LABEL}")' in second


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
    _failed(text)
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
