"""The guard's saved-login readiness lookup: the one login an agent may fill now, or the page keeps its decision.

The page, the browser session and the CDP connection are the fill executor tests' fakes
(test_browser_login_fill.world); the saved login is real in an isolated database, as in
test_browser_saved_login. The lookup reads no password: it answers a site and a username or None.
"""
from __future__ import annotations

import logging
import threading
import uuid
from types import SimpleNamespace

import pytest

from host_access import (
    browser_cdp, browser_fill_marks, browser_grant_records, browser_login_fill as fill, browser_login_ready,
    browser_login_page as page, browser_saved_fills,
)
from infra import saved_login_results, saved_login_scope, saved_logins
from infra.database import get_db
from test_browser_login_fill import SITE, USER, world, _audit  # noqa: F401 - the fixture and the audit reader

THREAD = "thread-ready"
PERSON = "person"
ENDPOINT = "ws://127.0.0.1:9/devtools/page/T1"
FRAME_SITE = "https://signin.example.org"


@pytest.fixture
def ready(world, monkeypatch):  # noqa: F811
    """The world's login owned by this thread's person, with the lookup's page answers under test control."""
    db = get_db()
    db.execute("INSERT INTO threads (id,user_id,title,created_at,updated_at) VALUES (?,?,?,?,?)",
               (THREAD, PERSON, "Bookkeeper", "t", "t"))
    db.commit()
    db.close()
    w = world
    w.listed, w.page_url, w.loader = page.PAGE_ADDRESS, f"{SITE}/login", "L1"
    w.grant, w.fenced, w.form = True, False, page.SignInForm(7, True)

    class Cdp:
        """The page's CDP connection: the frame tree and the page's own address, both under test control.

        As in Chrome, one connection is told of the page's frames once: a second search on it finds none."""

        def __init__(self, _endpoint) -> None:
            self.searched = False

        def search(self) -> bool:
            first, self.searched = not self.searched, True
            return first

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def call(self, method, **_params):
            if method == "Page.getFrameTree":
                return {"frameTree": {"frame": {"loaderId": w.loader, "url": w.page_url}}}
            if method == "Target.getTargetInfo":
                return {"targetInfo": {"url": w.page_url}}
            raise AssertionError(method)

    async def listing(cdp):
        return w.listed if cdp.search() else None

    async def find(cdp, site, _normalize):
        return w.form if cdp.search() else "no_field"

    monkeypatch.setattr(browser_cdp, "CdpClient", Cdp)
    monkeypatch.setattr(page, "listing_origin", listing)
    monkeypatch.setattr(page, "find_form", find)
    monkeypatch.setattr(saved_login_scope, "may_fill", lambda *_a, **_k: w.grant)
    monkeypatch.setattr(browser_grant_records, "fenced", lambda _profile: w.fenced)
    for held in (browser_fill_marks._scripted, browser_fill_marks._session_marks, browser_fill_marks._site_marks,
                 browser_saved_fills._saved_fills, browser_saved_fills._tried_fills):
        held.clear()
    yield w
    for held in (browser_fill_marks._scripted, browser_fill_marks._session_marks, browser_fill_marks._site_marks,
                 browser_saved_fills._saved_fills, browser_saved_fills._tried_fills):
        held.clear()


async def _lookup(w) -> tuple[str, str] | None:
    runtime = SimpleNamespace(record=SimpleNamespace(session="s1", site_profile=None))
    return await browser_login_ready.ready_login(THREAD, runtime, None, ENDPOINT, w.loader)


@pytest.mark.asyncio
async def test_the_one_approved_login_on_the_pages_own_site_is_ready(ready):
    assert await _lookup(ready) == (SITE, USER)


@pytest.mark.asyncio
async def test_the_saved_logins_are_read_off_the_event_loop(ready, monkeypatch):
    """A slow store must not hold up everything else the server is doing."""
    read, readers = browser_login_ready._usable, []

    def usable(*args):
        readers.append(threading.get_ident())
        return read(*args)

    monkeypatch.setattr(browser_login_ready, "_usable", usable)
    assert await _lookup(ready) == (SITE, USER)
    assert len(readers) == 1 and readers[0] != threading.get_ident()


@pytest.mark.asyncio
async def test_a_login_saved_for_the_password_frames_own_site_is_ready(ready):
    ready.listed = FRAME_SITE
    saved_logins.save_login(site=FRAME_SITE, username=USER, password=f"Sentinel-{uuid.uuid4().hex}", saved_by=PERSON)
    assert await _lookup(ready) == (FRAME_SITE, USER)


@pytest.mark.asyncio
async def test_a_page_site_login_does_not_answer_for_another_sites_frame(ready):
    ready.listed = FRAME_SITE  # the field's frame is another site; the saved login is only for the page's own
    assert await _lookup(ready) is None


@pytest.mark.asyncio
async def test_a_page_whose_sign_in_frame_names_no_site_is_not_ready(ready):
    ready.listed = None  # listing_origin's None: the fields split across frames, or none is https
    assert await _lookup(ready) is None


@pytest.mark.asyncio
async def test_no_logins_or_several_are_not_ready(ready):
    ready.listed = FRAME_SITE  # nobody saved anything for this frame's site
    assert await _lookup(ready) is None
    ready.listed = SITE
    saved_logins.save_login(site=SITE, username="second@example.com", password=f"S-{uuid.uuid4().hex}",
                            saved_by=PERSON)
    assert await _lookup(ready) is None


@pytest.mark.asyncio
async def test_a_login_someone_else_saved_is_not_ready(ready):
    db = get_db()
    db.execute("UPDATE saved_logins SET saved_by = 'someone' WHERE site = ?", (SITE,))
    db.commit()
    db.close()
    assert await _lookup(ready) is None


@pytest.mark.asyncio
async def test_without_an_approval_that_may_fill_now_it_is_not_ready(ready):
    ready.grant = False
    assert await _lookup(ready) is None


@pytest.mark.asyncio
async def test_a_clear_fencing_the_profile_is_not_ready(ready):
    ready.fenced = True
    assert await _lookup(ready) is None


@pytest.mark.asyncio
async def test_a_document_an_agent_script_touched_is_not_ready(ready):
    browser_fill_marks._scripted.setdefault(THREAD, set()).add("L1")
    assert await _lookup(ready) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("refusal", ["no_field", "hidden_frame", "http_frame", "frame_origin", "form_action",
                                     "insecure_action", "get_form"])
async def test_a_form_the_fill_itself_refuses_is_not_ready(ready, refusal):
    ready.form = refusal
    assert await _lookup(ready) is None


@pytest.mark.asyncio
async def test_a_field_that_asks_for_a_new_password_is_not_ready(ready):
    ready.form = page.SignInForm(7, True, new_password=True)
    assert await _lookup(ready) is None


@pytest.mark.asyncio
async def test_a_fill_tried_on_this_visit_is_not_ready_until_the_page_is_another_visit(ready):
    browser_saved_fills.mark_tried_fill(THREAD, "s1", "L1")
    assert await _lookup(ready) is None
    browser_saved_fills.drop_other_visit(THREAD, "L2")  # the guard sees the page moved on
    assert await _lookup(ready) == (SITE, USER)
    ready.loader = "L2"  # the new visit, with a fill tried on it
    browser_saved_fills.mark_tried_fill(THREAD, "s1", "L2")
    assert await _lookup(ready) is None
    browser_saved_fills.drop_thread(THREAD)  # the browser closed
    assert await _lookup(ready) == (SITE, USER)


@pytest.mark.asyncio
async def test_a_lookup_that_raises_answers_none_and_logs_only_the_exception_type(ready, monkeypatch, caplog):
    sentinel = f"Sentinel-{uuid.uuid4().hex}"

    async def raising(_cdp):
        raise ValueError(f"the page carried {sentinel}")

    monkeypatch.setattr(page, "listing_origin", raising)
    caplog.set_level(logging.DEBUG)
    assert await _lookup(ready) is None
    assert sentinel not in caplog.text and "the page carried" not in caplog.text
    assert "ValueError" in caplog.text


@pytest.mark.asyncio
async def test_a_fill_whose_result_never_arrived_is_never_ready_again_even_on_a_new_document(ready):
    """An unconfirmed submit leaves the login usable, and a new document is a new visit."""
    ready.outcome = "unknown"
    text = await fill.fill_saved_login(THREAD, ready.login_id)
    assert text == fill.UNKNOWN.format(site=SITE, username=USER)
    assert _audit(ready.login_id) == ["unknown"]  # the fill's own record, driven through the real executor
    assert await _lookup(ready) is None  # this document: the fill's tried mark
    browser_saved_fills.drop_other_visit(THREAD, "L2")  # the page moved on to a new document, as the guard's check does
    ready.loader = "L2"
    assert await _lookup(ready) is None  # the session's mark and the history hold it, not the visit's mark


@pytest.mark.asyncio
async def test_a_signed_in_fill_asked_for_again_on_a_new_document_gets_todays_step(ready):
    """A site that returns to its username page after a wrong password must not send the fill round again."""
    ready.outcome = "signed_in"
    text = await fill.fill_saved_login(THREAD, ready.login_id)
    assert text == saved_login_results.FILLED.format(site=SITE, username=USER)
    assert _audit(ready.login_id) == ["filled"]
    browser_saved_fills.drop_other_visit(THREAD, "L2")
    ready.loader = "L2"
    assert await _lookup(ready) is None


@pytest.mark.asyncio
async def test_a_fill_refused_before_it_typed_leaves_the_next_document_ready(ready):
    """The username-first page: nothing typed, nothing recorded, so the password page is still the fill's."""
    ready.form = "no_field"
    text = await fill.fill_saved_login(THREAD, ready.login_id)
    assert "wasn't filled" in text
    assert _audit(ready.login_id) == []
    browser_saved_fills.drop_other_visit(THREAD, "L2")
    ready.form = page.SignInForm(7, True)  # the next document shows the form the fill accepts
    ready.loader = "L2"
    assert await _lookup(ready) == (SITE, USER)


@pytest.mark.asyncio
async def test_a_login_this_thread_never_used_is_ready_after_another_was_typed_in_the_session(ready):
    """The session's mark is not the history: a different site's own ready login is still the fill's."""
    assert await fill.fill_saved_login(THREAD, ready.login_id) == saved_login_results.FILLED.format(site=SITE, username=USER)
    saved_logins.save_login(site=FRAME_SITE, username=USER, password=f"[REDACTED]{uuid.uuid4().hex}", saved_by=PERSON)
    ready.listed, ready.loader = FRAME_SITE, "L3"
    assert await _lookup(ready) == (FRAME_SITE, USER)


@pytest.mark.asyncio
async def test_a_login_used_in_an_earlier_browser_is_ready_again_when_this_session_typed_nothing(ready):
    """Both halves hold: a history row with nothing typed in this session is today's behaviour, ready."""
    ready.outcome = "unknown"
    await fill.fill_saved_login(THREAD, ready.login_id)
    browser_saved_fills.drop_thread(THREAD)  # the browser closed: this session's marks are gone
    ready.loader = "L2"
    assert await _lookup(ready) == (SITE, USER)
