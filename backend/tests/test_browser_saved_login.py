"""browser_fill's saved-login path: what an agent may name, what it is told, and that the password never shows.

The page and browser session are the fill executor tests' fakes (test_browser_login_fill.world); the approval,
the saved login and the result functions are real, in an isolated database.
"""
from __future__ import annotations

import logging

import pytest

from host_access import browser_login_fill as fill
from infra import product_events, saved_fill_identity, saved_login_fills, saved_login_scope, saved_logins
from infra.database import get_db
from test_browser_login_fill import SITE, USER, world  # noqa: F401 - the fixture
import tools.browser_saved_login as choice
from tools.browser_actions import BrowserFillTool

@pytest.mark.asyncio
async def test_top_form_submit_returns_enter_after_unacknowledged_key_up(monkeypatch, caplog):
    import asyncio
    from host_access import browser_cdp, browser_login_page

    calls = []
    class Client:
        async def call(self, method, **params):
            calls.append((method, params))
            if method == "Runtime.callFunctionOn":
                return {"result": {"value": "enter"}}
            if params["type"] == "keyUp":
                await asyncio.Event().wait()
            return {}

    monkeypatch.setattr(browser_cdp.browser_cdp_input, "INPUT_ACK_TIMEOUT", 0.02)
    caplog.set_level(logging.INFO, logger=browser_cdp.browser_cdp_input.__name__)
    status = await asyncio.wait_for(browser_login_page.submit(Client(), browser_login_page.SignInForm(1, True)), 0.5)
    assert status == "enter"
    assert [params["type"] for method, params in calls if method == "Input.dispatchKeyEvent"] == ["keyDown", "keyUp"]
    assert "input acknowledgement timed out: Input.dispatchKeyEvent keyUp" in caplog.text


THREAD = "thread-fill"
PERSON = "person"
REAL_MAY_FILL = saved_login_scope.may_fill
REAL_PAGE_URL = choice._page_url


@pytest.fixture
def agent(world, monkeypatch):  # noqa: F811
    """The world's login, owned by the person whose agent thread calls, with the real grant check."""
    db = get_db()
    db.execute("INSERT INTO threads (id,user_id,title,created_at,updated_at) VALUES (?,?,?,?,?)",
               (THREAD, PERSON, "Bookkeeper", "t", "t"))
    db.commit()
    db.close()
    monkeypatch.setattr(saved_login_scope, "may_fill", REAL_MAY_FILL)
    monkeypatch.setattr(saved_login_fills, "_approvals", {})
    world.page_url = f"{SITE}/login"

    async def page_url(_thread_id):
        return world.page_url

    monkeypatch.setattr(choice, "_page_url", page_url)
    world.events = []
    monkeypatch.setattr(product_events, "emit_product_event",
                        lambda *args, **kwargs: world.events.append(repr((args, kwargs))))
    return world


async def _fill(**arguments) -> str:
    return await BrowserFillTool().execute(_thread_id=THREAD, **arguments)


def _requests() -> list[dict]:
    return saved_login_fills.listed(PERSON)


@pytest.mark.asyncio
@pytest.mark.parametrize("extra", [{"selector": "@e1"}, {"text": "x"}, {"selector": "@e1", "text": "x"}])
async def test_saved_login_with_a_selector_or_text_is_refused(agent, extra):
    assert await _fill(saved_login={"site": SITE, "username": USER}, **extra) == choice.EXCLUSIVE
    assert _requests() == [] and agent.typed == []


@pytest.mark.asyncio
@pytest.mark.parametrize("minutes", [0, -1, 31, 1.5, True, False, "30", "until_revoked"])
async def test_minutes_outside_one_to_thirty_or_not_a_whole_number_is_refused_never_clamped(agent, minutes):
    assert await _fill(saved_login={"site": SITE, "username": USER}, minutes=minutes) == choice.BAD_MINUTES
    assert _requests() == [] and agent.typed == []


@pytest.mark.asyncio
@pytest.mark.parametrize("saved_login", ["x", {}, {"site": SITE}, {"username": USER}, {"site": 1, "username": USER}])
async def test_a_saved_login_without_a_site_and_username_is_refused(agent, saved_login):
    assert await _fill(saved_login=saved_login) == choice.BAD_LOGIN


@pytest.mark.asyncio
async def test_a_request_asks_the_person_at_once_with_the_minutes_asked_for_and_fills_nothing(agent):
    text = await _fill(saved_login={"site": f"{SITE}/login?next=1", "username": USER}, minutes=20)
    assert text == fill.ASKED.format(site=SITE, username=USER)
    [request] = _requests()
    assert (request["state"], request["thread_id"], request["requested_duration_seconds"]) == (
        saved_login_fills.AWAITING_USER, THREAD, 1200)
    assert request["standing"] is False and agent.typed == []


@pytest.mark.asyncio
async def test_once_the_person_approves_the_same_call_fills_through_the_executor(agent, caplog):
    await _fill(saved_login={"site": SITE, "username": USER})
    [request] = _requests()
    saved_login_fills.approve_fill(request["id"], user_id=PERSON, revision=request["revision"],
                                   application_hash=request["application_hash"], duration_seconds=300)
    text = await _fill(saved_login={"site": SITE, "username": USER}, minutes=5)
    assert agent.typed == [(USER, agent.sentinel)]
    assert text not in {fill.ASKED.format(site=SITE, username=USER), choice.BAD_MINUTES}
    _never_shown(agent, caplog, text)


@pytest.mark.asyncio
async def test_a_login_another_person_saved_answers_exactly_as_one_that_doesnt_exist(agent):
    saved_logins.save_login(site=SITE, username="other@example.com", password="Another-secret-1", saved_by="someone")
    theirs = await _fill(saved_login={"site": SITE, "username": "other@example.com"})
    missing = await _fill(saved_login={"site": SITE, "username": "nobody@example.com"})
    assert theirs == missing == choice.NO_MATCH + choice.ON_PAGE.format(site=SITE, usernames=USER)
    assert _requests() == []


@pytest.mark.asyncio
async def test_a_grant_for_a_login_now_saved_by_someone_else_fills_nothing(agent):
    await _fill(saved_login={"site": SITE, "username": USER})
    [request] = _requests()
    saved_login_fills.approve_fill(request["id"], user_id=PERSON, revision=request["revision"],
                                   application_hash=request["application_hash"], duration_seconds=300)
    db = get_db()
    db.execute("UPDATE saved_logins SET saved_by = 'someone' WHERE id = ?", (agent.login_id,))
    db.commit()
    db.close()
    assert saved_login_scope.may_fill(THREAD, agent.login_id) is False
    assert agent.typed == []


@pytest.mark.parametrize("out_of_date", [False, True])
def test_a_request_for_another_persons_login_is_refused_on_the_server(agent, out_of_date):
    theirs = saved_logins.save_login(site=SITE, username="other@example.com", password="Another-secret-1",
                                     saved_by="someone")
    if out_of_date:
        saved_logins.mark_out_of_date(theirs)
    with pytest.raises(saved_login_fills.FillApprovalError) as refused:
        saved_login_fills.request_fill(THREAD, theirs, requested_seconds=60)
    # Ownership is checked first, so the refusal names neither their site nor their username.
    assert SITE not in str(refused.value) and "other@example.com" not in str(refused.value)
    assert _requests() == []


@pytest.mark.asyncio
async def test_the_executor_answers_another_persons_out_of_date_login_with_no_step_for_this_person(agent, monkeypatch):
    theirs = saved_logins.save_login(site=SITE, username="other@example.com", password=agent.sentinel + "-other",
                                     saved_by="someone")
    saved_logins.mark_out_of_date(theirs)
    declared = []

    async def person_step(*args):
        declared.append(args)
        return "step"

    monkeypatch.setattr(fill, "_person_step", person_step)
    text = await fill.fill_saved_login(THREAD, theirs)
    assert declared == [] and text == saved_fill_identity._NOT_THEIRS
    assert _requests() == []


@pytest.mark.asyncio
@pytest.mark.parametrize("page_url", [None, "about:blank"])
async def test_with_no_sign_in_page_read_the_refusal_says_to_open_it(agent, page_url):
    """#3937: an empty list from no readable page is not 'no login on this site'; the agent is told to open it."""
    agent.page_url = page_url
    text = await _fill(saved_login={"site": SITE, "username": "nobody@example.com"})
    assert text == choice.NO_MATCH + choice.NO_PAGE
    assert "this page's site" not in text


@pytest.mark.asyncio
@pytest.mark.parametrize("page_url", ["http://example.com/login", choice.READ_NO_SITE])
async def test_a_read_sign_in_page_with_no_one_https_site_never_says_to_try_again(agent, page_url):
    """An http page, or sign-in fields split across more than one frame, was read: reopening it gives the same
    answer, so the agent is told that, not to open the page and try again."""
    agent.page_url = page_url
    text = await _fill(saved_login={"site": SITE, "username": "nobody@example.com"})
    assert text == choice.NO_MATCH + choice.NO_ONE_SITE
    assert "try again" not in text.lower()


@pytest.mark.asyncio
async def test_the_list_covers_only_the_current_pages_site_and_names_it_when_empty(agent):
    agent.page_url = "https://elsewhere.example/login"
    text = await _fill(saved_login={"site": SITE, "username": "nobody@example.com"})
    assert text == choice.NO_MATCH + " You may use no saved login on this page, with site https://elsewhere.example."


@pytest.mark.asyncio
async def test_the_list_names_usernames_only_never_an_id_status_or_password(agent, caplog):
    saved_logins.mark_out_of_date(agent.login_id)
    text = await _fill(saved_login={"site": SITE, "username": "nobody@example.com"})
    assert text == choice.NO_MATCH + choice.ON_PAGE.format(site=SITE, usernames=USER)
    assert agent.login_id not in text and "date" not in text
    _never_shown(agent, caplog, text)


@pytest.mark.asyncio
async def test_a_list_chosen_by_a_sign_in_frame_on_another_site_names_that_site_and_naming_it_asks(agent):
    """#3937: the sign-in field sits in a frame from the saved login's site, on a page from another site. The agent
    names the page's site and is refused; the list names the frame's site, and naming that site reaches the login."""
    agent.page_url = f"{SITE}/sign-in-frame"  # _page_url's answer: the origin of the frame holding the field
    refused = await _fill(saved_login={"site": "https://shop.example.net", "username": USER})
    assert refused == ("No saved login you may use matches that site and username.\nSaved logins you may use on this "
                       f"page, with site {SITE}: {USER}.")
    assert _requests() == []
    named = await _fill(saved_login={"site": SITE, "username": USER})
    assert named == fill.ASKED.format(site=SITE, username=USER)
    [request] = _requests()
    assert request["thread_id"] == THREAD and agent.typed == []


@pytest.mark.asyncio
async def test_a_browser_that_never_answers_the_page_read_leaves_the_list_out_within_its_limit(monkeypatch):
    """The page-address read is bounded by the browser call limit, so a hung browser costs seconds, not the turn."""
    import asyncio
    from types import SimpleNamespace

    from host_access import browser_cdp, processes

    class Silent:
        def __init__(self, _endpoint):
            self.attached, self.session_id, self.parents = [], None, {}

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return None

        async def call(self, _method, **_params):
            await asyncio.Event().wait()

    async def yes(_thread_id):
        return True

    async def endpoint(_thread_id):
        return "ws://page.test/current"

    sessions = SimpleNamespace(has_session=yes, page_endpoint=endpoint)
    monkeypatch.setattr(processes, "PROCESS_OWNER", SimpleNamespace(browser_sessions=lambda: sessions))
    monkeypatch.setattr(browser_cdp, "CdpClient", Silent)
    monkeypatch.setattr(browser_cdp, "BROWSER_CALL_TIMEOUT", 0.05)
    assert await asyncio.wait_for(REAL_PAGE_URL(THREAD), 2) is None


@pytest.mark.asyncio
@pytest.mark.parametrize(("listed", "expected"), [
    # The sign-in field is in a frame: its frame's origin chooses the list, never the page's address.
    ("https://id.example.com", "https://id.example.com"),
    ("page", "https://shop.example.net/checkout"),
    # Fields in more than one frame, or a frame that isn't https: read, with no one site to list by.
    (None, ""),
])
async def test_the_list_is_chosen_by_the_sign_in_fields_frame_then_the_page_address(monkeypatch, listed, expected):
    from types import SimpleNamespace

    from host_access import browser_cdp, browser_login_page, processes

    class Page:
        def __init__(self, _endpoint):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return None

        async def call(self, method, **_params):
            assert method == "Target.getTargetInfo"
            return {"targetInfo": {"url": "https://shop.example.net/checkout"}}

    async def yes(_thread_id):
        return True

    async def endpoint(_thread_id):
        return "ws://page.test/current"

    async def listing_origin(_cdp):
        return listed

    sessions = SimpleNamespace(has_session=yes, page_endpoint=endpoint)
    monkeypatch.setattr(processes, "PROCESS_OWNER", SimpleNamespace(browser_sessions=lambda: sessions))
    monkeypatch.setattr(browser_cdp, "CdpClient", Page)
    monkeypatch.setattr(browser_login_page, "listing_origin", listing_origin)
    assert await REAL_PAGE_URL(THREAD) == expected


def _never_shown(w, caplog, *texts: str) -> None:
    """The saved value and its length are in no result, log record, event or person-step instruction."""
    caplog.set_level(logging.DEBUG)
    held = [caplog.text, *texts, *w.owner.declared, *w.events]
    assert not any(w.sentinel in text for text in held)
    assert not any(f"{len(w.sentinel)} char" in text for text in held)
