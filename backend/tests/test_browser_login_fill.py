"""The saved-login fill executor's decisions, with the page and the browser session faked.

Real Chrome is in test_browser_login_fill_e2e.py. These drive `fill_saved_login` against a real saved login in
an isolated database, so the approval, the read of the saved value and the result functions are Governance's
own; only the page (browser_login_page), the browser session and the settle are stand-ins.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import uuid
from types import SimpleNamespace

import pytest

from host_access import (
    browser_cdp, browser_control, browser_fill_marks, browser_grant_records as records, browser_login_fill as fill,
    browser_login_page as page, browser_login_requests,
    browser_saved_fills, browser_session_commands, browser_step_lifecycle,
)
from host_access.browser_session_state import BrowserSessionError
from host_access.browser_shown import SHOWN
from infra import key_store_values, saved_login_fills, saved_login_results, saved_login_scope, saved_logins
from infra.database import get_db
from infra.settings import set_devices_outside_address

THREAD = "thread-fill"
SITE = "https://example.com"
USER = "me@example.com"
ENDPOINT = "ws://127.0.0.1:9/devtools/page/T1"


class Owner:
    def __init__(self, declare: BaseException | None = None) -> None:
        self.runtime = SimpleNamespace(action_lock=asyncio.Lock(), record=SimpleNamespace(session="s1", site_profile=None))
        self.declared: list[str] = []
        self.declare = declare

    async def _pin_native(self) -> None:
        return None

    async def _admit(self, _thread_id, **_kwargs):
        return self.runtime

    async def declare_person_step(self, _thread_id, instruction):
        self.declared.append(instruction)
        if self.declare is not None:
            raise self.declare


REAL_REQUESTS = page.Requests
REAL_SETTLED = fill._settled


class Requests:
    def __init__(self, _site_domain, _document="") -> None:
        pass

    async def start(self, _endpoint):
        return None

    def submitted(self, _now):
        return None

    async def stop(self):
        return None


@pytest.fixture
def world(isolated_db, tmp_path, monkeypatch, caplog):
    """A saved login, a faked page that fills cleanly, and a record of every step in order."""
    root = tmp_path / "state"
    root.mkdir()
    monkeypatch.setattr("infra.config.STATE_ROOT", root)
    sentinel = f"Sentinel-{uuid.uuid4().hex}"
    login_id = saved_logins.save_login(site=SITE, username=USER, password=sentinel, saved_by="person")
    caplog.set_level(logging.DEBUG)
    w = SimpleNamespace(login_id=login_id, sentinel=sentinel, owner=Owner(), steps=[], typed=[], sites=[], loaders=["L1"],
                        grants=[True], form=page.SignInForm(7, True), outcome="signed_in", linked=False)
    _clear_marks()

    def may_fill(thread_id, login, *, db=None):
        w.steps.append("may_fill")
        return w.grants.pop(0) if len(w.grants) > 1 else w.grants[0]

    real_resolve, real_mark = key_store_values.resolve, browser_saved_fills.mark_saved_fill

    def resolve(*args, **kwargs):
        w.steps.append("read")
        return real_resolve(*args, **kwargs)

    def mark(*args):
        w.steps.append("mark")
        real_mark(*args)

    async def endpoint(_command):
        return ENDPOINT

    async def browser(_command, _refusal):
        return "ws://127.0.0.1:9/devtools/browser/B"

    class Cdp:
        """The page's CDP connection: it hasn't crashed, and its frame tree's document is the current loader."""

        def __init__(self, _endpoint) -> None:
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def call(self, method, **_params):
            assert method in {"Inspector.enable", "Page.getFrameTree"}
            return {"frameTree": {"frame": {"loaderId": w.loaders[0], "url": f"{SITE}/login"}}}

    async def command(_owner, _runtime, _lease, args, _timeout):
        w.steps.append(args[0])

    async def find(_cdp, site, _normalize):
        w.steps.append("find")
        return w.form

    async def type_values(_cdp, _form, username, value):
        w.steps.append("type")
        w.typed.append((username, value))
        return "typed"

    async def submit(_cdp, _form):
        w.steps.append("submit")
        return "enter"

    async def settled(_endpoint, _domain, _requests, sites=frozenset()):
        w.sites.append(sites)
        return w.outcome

    async def linked(_cdp, _target):
        return w.linked

    monkeypatch.setattr(fill, "_owner", lambda: w.owner)
    monkeypatch.setattr(saved_login_scope, "may_fill", may_fill)
    monkeypatch.setattr(key_store_values, "resolve", resolve)
    monkeypatch.setattr(browser_saved_fills, "mark_saved_fill", mark)
    monkeypatch.setattr(browser_cdp, "page_endpoint", endpoint)
    monkeypatch.setattr(browser_cdp, "browser_endpoint", browser)
    monkeypatch.setattr(browser_session_commands, "_command", command)
    monkeypatch.setattr(browser_cdp, "CdpClient", Cdp)
    monkeypatch.setattr(page, "linked_windows", linked)
    monkeypatch.setattr(page, "find_form", find)
    monkeypatch.setattr(page, "type_values", type_values)
    monkeypatch.setattr(page, "submit", submit)
    monkeypatch.setattr(page, "Requests", Requests)
    monkeypatch.setattr(fill, "_settled", settled)
    yield w
    _clear_marks()


def _clear_marks() -> None:
    for held in (browser_fill_marks._scripted, browser_fill_marks._session_marks, browser_fill_marks._site_marks,
                 browser_saved_fills._saved_fills):
        held.clear()


def _never_shown(w, caplog, *texts: str) -> None:
    """The saved value is in no returned text, log record, person-step instruction or module global."""
    held = [caplog.text, *texts, *w.owner.declared,
            *(repr(vars(module)) for module in (fill, page, browser_fill_marks, browser_control, saved_login_fills))]
    assert not any(w.sentinel in text for text in held)


def _results(monkeypatch) -> list[str]:
    called: list[str] = []
    for name in ("fill_succeeded", "fill_failed", "fill_unknown"):
        def recording(*a, _real=getattr(saved_login_results, name), _name=name):
            called.append(_name)
            return _real(*a)
        monkeypatch.setattr(saved_login_results, name, recording)
    return called


@pytest.mark.asyncio
@pytest.mark.parametrize(("answer", "recorded"), [
    ({"storageKey": f"{SITE}/^0https://outer.org"}, ((f"{SITE}/^0https://outer.org",), True)),
    ({"storageKey": "https://outer.org/"}, ((), False)),
    ({}, ((), False)),
    (BrowserSessionError("https://outer.org"), ((), False)),
])
async def test_a_frames_storage_key_is_recorded_before_typing_and_never_stops_the_fill(
        world, tmp_path, caplog, answer, recorded):
    profile = str(tmp_path / "profile")
    world.owner.runtime.record.site_profile = profile
    for rows in (records._states, records._grants, records._generation, records._fences, records._watched):
        rows.clear()
    records.arm(profile, SITE)

    async def call(method, **params):
        world.steps.append((method, params))
        if isinstance(answer, Exception):
            raise answer
        return answer

    world.form = page.SignInForm(7, False, SimpleNamespace(call=call), "F1")
    await fill.fill_saved_login(THREAD, world.login_id)
    asked = world.steps.index(("Storage.getStorageKeyForFrame", {"frameId": "F1"}))
    assert asked < world.steps.index("type") and world.steps[-1] == "submit"
    assert records.frames(profile, "example.com") == recorded
    assert "outer.org" not in caplog.text


@pytest.mark.asyncio
async def test_without_a_live_approval_the_person_is_asked_and_nothing_is_filled(world, monkeypatch, caplog):
    world.grants = [False]
    asked = []
    monkeypatch.setattr(saved_login_fills, "request_fill", lambda *args, **kwargs: asked.append((args, kwargs)) or {})
    text = await fill.fill_saved_login(THREAD, world.login_id, requested_seconds=600)
    assert text == fill.ASKED.format(site=SITE, username=USER)
    assert asked == [((THREAD, world.login_id), {"requested_seconds": 600})]
    assert "read" not in world.steps and not world.typed
    _never_shown(world, caplog, text)


@pytest.mark.asyncio
async def test_an_out_of_date_login_gives_the_person_its_sign_in_with_the_approved_refusal(world, caplog):
    world.grants = [False]
    _out_of_date_for_own_agent(world)
    text = await fill.fill_saved_login(THREAD, world.login_id)
    refusal = f"The saved login for {SITE} ({USER}) is out of date. The person has a step to sign in to {SITE} themselves."
    assert text == f"{refusal} {browser_control.PERSON_STEP}{browser_control.seen_by_person(THREAD)}"
    assert world.owner.declared == ["Sign in to example.com yourself."] and not world.typed
    _never_shown(world, caplog, text)


@pytest.mark.asyncio
async def test_a_login_for_corsia_itself_is_refused_and_gives_the_person_no_step(world, caplog):
    world.grants = [False]
    _out_of_date_for_own_agent(world)
    await asyncio.to_thread(set_devices_outside_address, "example.com")
    text = await fill.fill_saved_login(THREAD, world.login_id)
    assert text == f"The saved login for {SITE} wasn't used: that's CORSIA itself, and the person signs in to CORSIA themselves."
    assert text.failed and world.owner.declared == [] and not world.typed
    assert saved_login_fills.listed("person") == []
    _never_shown(world, caplog, text)


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [BrowserSessionError(browser_control.DECLARATION_NOT_RECORDED),
                                     BrowserSessionError(browser_control.PASSWORD_PAGE_UNRECORDED), RuntimeError("down")])
async def test_a_person_step_that_cant_be_recorded_says_so(world, failure):
    world.grants = [False]
    _out_of_date_for_own_agent(world)
    world.owner.declare = failure
    assert await fill.fill_saved_login(THREAD, world.login_id) == browser_control.DECLARATION_NOT_RECORDED


@pytest.mark.asyncio
async def test_a_step_already_open_on_the_sign_in_page_counts_as_the_persons_step(world):
    world.grants = [False]
    _out_of_date_for_own_agent(world)
    world.owner.declare = BrowserSessionError(browser_control.PASSWORD_PAGE + " The page is open.")
    text = await fill.fill_saved_login(THREAD, world.login_id)
    assert text.endswith(browser_control.PERSON_STEP + browser_control.seen_by_person(THREAD))


@pytest.mark.asyncio
async def test_the_document_and_session_are_marked_once_the_value_is_read_and_before_it_is_typed(world, caplog):
    text = await fill.fill_saved_login(THREAD, world.login_id)
    assert world.steps[world.steps.index("read") - 1] == "may_fill"
    assert world.steps[-6:] == ["may_fill", "read", "may_fill", "mark", "type", "submit"]
    assert world.typed == [(USER, world.sentinel)]
    # The mark names the document checked before typing: only it gets the filled-field allowlist.
    assert browser_saved_fills.saved_fill_session(THREAD, "s1")
    assert browser_control._saved_fill_document(THREAD, "s1", world.loaders[0])
    assert not browser_control._saved_fill_document(THREAD, "s1", "a-later-document")
    _never_shown(world, caplog, text)


@pytest.mark.asyncio
async def test_missing_password_does_not_ask_type_submit_or_record(world, monkeypatch):
    key_store_values._write({})
    results = _results(monkeypatch)
    async def unexpected_ask(*args, **kwargs):
        pytest.fail('missing value opened an approval request')
    monkeypatch.setattr(fill, '_ask', unexpected_ask)
    text = await fill.fill_saved_login(THREAD, world.login_id)
    assert text == (f"The saved login for {SITE} wasn't filled: its saved password is missing. "
                    'Ask the person to save it again in Settings › Credentials.')
    assert not world.typed and 'submit' not in world.steps and results == []
    assert not browser_saved_fills.saved_fill_session(THREAD, 's1')  # nothing was filled, so nothing is limited


@pytest.mark.asyncio
@pytest.mark.parametrize("grants, read", [([True, False], False), ([True, True, False], True)],
                         ids=["before the read", "during the read"])
async def test_an_approval_that_ends_before_typing_types_nothing_and_limits_nothing(world, grants, read):
    world.grants = grants
    text = await fill.fill_saved_login(THREAD, world.login_id)
    assert text == fill.REFUSED["no_grant"].format(site=SITE) and not world.typed
    assert ("read" in world.steps) is read and not browser_saved_fills.saved_fill_session(THREAD, "s1")


@pytest.mark.asyncio
async def test_a_sign_in_that_worked_calls_only_fill_succeeded(world, monkeypatch, caplog):
    called = _results(monkeypatch)
    text = await fill.fill_saved_login(THREAD, world.login_id)
    assert called == ["fill_succeeded"]
    assert text == f"Signed in to {SITE} as {USER} with the saved login."
    assert world.sites == [frozenset({"example.com"})]  # the page's own site, read from its frame tree
    _never_shown(world, caplog, text)


@pytest.mark.asyncio
async def test_a_rejected_sign_in_calls_only_fill_failed_and_gives_the_person_the_sign_in(world, monkeypatch, caplog):
    called = _results(monkeypatch)
    world.outcome = "rejected"
    text = await fill.fill_saved_login(THREAD, world.login_id)
    assert called == ["fill_failed"]
    rejected = (f"The saved login for {SITE} ({USER}) didn't work, so it's now marked out of date. "
                f"The person has a step to sign in to {SITE} themselves.")
    assert text == f"{rejected} {browser_control.PERSON_STEP}{browser_control.seen_by_person(THREAD)}"
    assert saved_logins.get_login(world.login_id).status == saved_logins.STATUS_OUT_OF_DATE
    assert world.owner.declared == ["Sign in to example.com yourself."]
    _never_shown(world, caplog, text)


@pytest.mark.asyncio
async def test_a_result_the_page_never_showed_records_it_as_unknown(world, monkeypatch):
    called = _results(monkeypatch)
    world.outcome = "unknown"
    assert await fill.fill_saved_login(THREAD, world.login_id) == fill.UNKNOWN.format(site=SITE, username=USER)
    assert called == ["fill_unknown"]


def _out_of_date_for_own_agent(w) -> None:
    """Mark the login out of date, called from its person's own agent thread (ownership is checked first)."""
    db = get_db()
    db.execute("INSERT INTO threads (id,user_id,title,created_at,updated_at) VALUES (?,?,?,?,?)",
               (THREAD, "person", "Bookkeeper", "t", "t"))
    db.commit()
    db.close()
    saved_logins.mark_out_of_date(w.login_id)


def _audit(login_id: str) -> list[str]:
    db = get_db()
    try:
        return [row[0] for row in db.execute(
            "SELECT result FROM saved_login_fill_audit WHERE login_id = ?", (login_id,)).fetchall()]
    finally:
        db.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("end", ["unknown", "unsubmitted", "type_changed", "type_raises", "submit_raises",
                                 "settle_raises"])
async def test_every_end_after_typing_began_without_a_known_result_writes_one_unknown_row(world, monkeypatch, end):
    async def raises(*_args):
        raise RuntimeError("down")

    def answers(status):
        async def answer(*_args):
            return status
        return answer

    if end == "unknown":
        world.outcome = "unknown"
    elif end == "unsubmitted":
        monkeypatch.setattr(page, "submit", answers("unsubmitted"))
    elif end == "type_changed":
        monkeypatch.setattr(page, "type_values", answers("changed"))
    elif end == "type_raises":
        monkeypatch.setattr(page, "type_values", raises)
    elif end == "submit_raises":
        monkeypatch.setattr(page, "submit", raises)
    else:
        monkeypatch.setattr(fill, "_settled", raises)
    called = _results(monkeypatch)
    text = await fill.fill_saved_login(THREAD, world.login_id)
    assert called == ["fill_unknown"] and _audit(world.login_id) == ["unknown"]
    # The text agrees with the row: once the value may be in the page, nothing says it wasn't filled.
    status = {"unknown": "unknown", "settle_raises": "unknown", "unsubmitted": "unsubmitted",
              "type_changed": "changed", "type_raises": "uncertain", "submit_raises": "uncertain"}[end]
    line = fill.UNKNOWN if status == "unknown" else fill.REFUSED[status]
    assert text == line.format(site=SITE, username=USER)


@pytest.mark.asyncio
@pytest.mark.parametrize(("outcome", "row"), [("signed_in", "filled"), ("rejected", "rejected")])
async def test_a_known_result_writes_only_its_own_row(world, outcome, row):
    world.outcome = outcome
    await fill.fill_saved_login(THREAD, world.login_id)
    assert _audit(world.login_id) == [row]


@pytest.mark.asyncio
async def test_nothing_typed_writes_no_row(world):
    world.grants = [True, False]
    await fill.fill_saved_login(THREAD, world.login_id)
    assert _audit(world.login_id) == []


@pytest.mark.asyncio
async def test_a_failed_unknown_record_keeps_the_fills_own_line(world, monkeypatch, caplog):
    world.outcome = "unknown"

    def broken(*_args):
        raise ValueError(f"no login {world.sentinel}")

    monkeypatch.setattr(saved_login_results, "fill_unknown", broken)
    text = await fill.fill_saved_login(THREAD, world.login_id)
    assert text == fill.UNKNOWN.format(site=SITE, username=USER)
    _never_shown(world, caplog, text)


@pytest.mark.asyncio
async def test_a_login_no_longer_saved_says_so(world, monkeypatch):
    def gone(*_args, **_kwargs):
        raise ValueError("not saved")

    monkeypatch.setattr(saved_logins, "get_login", gone)
    assert await fill.fill_saved_login(THREAD, world.login_id) == fill.REFUSED["gone"]


@pytest.mark.asyncio
async def test_a_get_sign_in_form_is_refused_before_any_read_and_is_the_persons_step(world, caplog):
    world.form = "get_form"
    text = await fill.fill_saved_login(THREAD, world.login_id)
    lead = fill.REFUSED["get_form"].format(site=SITE)
    assert text == f"{lead} {browser_control.PERSON_STEP}{browser_control.seen_by_person(THREAD)}"
    assert world.owner.declared == ["Sign in to example.com yourself."]
    assert "read" not in world.steps and "mark" not in world.steps and not world.typed
    _never_shown(world, caplog, text)


# Every status _fill can end in: find_form's refusals, type_values's and the fill's own.
STATUSES = ["signed_in", "rejected", "not_clean", "unknown", "no_field", "http_frame", "frame_origin",
            "form_action", "insecure_action", "get_form", "changed", "no_grant", "page", "unsubmitted"]


@pytest.mark.asyncio
async def test_every_status_has_its_own_line_and_none_falls_through(world):
    login = saved_logins.get_login(world.login_id)
    lines = {}
    for status in STATUSES:
        browser_saved_fills._saved_fills.clear()
        lines[status] = await fill._result(world.owner, THREAD, login, status)
    assert len(set(lines.values())) == len(STATUSES), lines
    assert all("{" not in line for line in lines.values()), lines
    with pytest.raises(KeyError):
        await fill._result(world.owner, THREAD, login, "a-status-with-no-line")


@pytest.mark.asyncio
async def test_a_document_an_agent_scripted_is_the_persons_sign_in_with_no_reload(world, caplog):
    # The agent's eval marks this document and its site, as before_agent_command does for any agent script.
    await browser_fill_marks.before_agent_command(THREAD, "s1", ENDPOINT, ("eval", "document.title"))
    assert browser_fill_marks.scripted(THREAD, "L1") and browser_fill_marks.site_marked(THREAD, "s1", "example.com")
    text = await fill.fill_saved_login(THREAD, world.login_id)
    assert text == f"{fill.NOT_CLEAN.format(site=SITE)} {browser_control.PERSON_STEP}{browser_control.seen_by_person(THREAD)}"
    assert "reload" not in world.steps and "read" not in world.steps and not world.typed
    _never_shown(world, caplog, text)


@pytest.mark.asyncio
@pytest.mark.parametrize("dirty", ["route", "script_on_another_page_of_the_site", "linked_window"])
async def test_a_marked_or_linked_page_is_the_persons_step_with_no_reload(world, dirty, caplog):
    if dirty == "route":
        await browser_fill_marks.before_agent_command(THREAD, "s1", ENDPOINT, ("network", "route", "*"))
    elif dirty == "script_on_another_page_of_the_site":
        # The script ran in an earlier document of the saved site; this one is new, but the site is marked.
        world.loaders = ["L0"]
        await browser_fill_marks.before_agent_command(THREAD, "s1", ENDPOINT, ("eval", "1"))
        world.loaders = ["L1"]
    else:
        world.linked = True
    text = await fill.fill_saved_login(THREAD, world.login_id)
    lead = fill.NOT_CLEAN.format(site=SITE)
    assert text == f"{lead} {browser_control.PERSON_STEP}{browser_control.seen_by_person(THREAD)}"
    assert "reload" not in world.steps and "read" not in world.steps and not world.typed
    _never_shown(world, caplog, text)


@pytest.mark.asyncio
@pytest.mark.parametrize("steps", [
    (f"open {SITE}/account", "eval window.addEventListener('submit', () => {})"),
    ("tab 2", "eval window.addEventListener('submit', () => {})"),
    ("click @e4", "wait --fn window.ready"),
])
async def test_a_batch_that_runs_script_after_moving_documents_leaves_the_sign_in_to_the_person(world, steps, caplog):
    # The batch's script may run in a document opened or switched to by an earlier step, so the session is marked.
    await browser_fill_marks.before_agent_command(THREAD, "s1", ENDPOINT, ("batch", *steps))
    text = await fill.fill_saved_login(THREAD, world.login_id)
    assert text == f"{fill.NOT_CLEAN.format(site=SITE)} {browser_control.PERSON_STEP}{browser_control.seen_by_person(THREAD)}"
    assert "read" not in world.steps and not world.typed
    _never_shown(world, caplog, text)


@pytest.mark.asyncio
async def test_a_requests_watch_that_fails_to_start_still_closes_its_socket(world, monkeypatch, caplog):
    closed = []

    class Failing:
        def __init__(self, _endpoint) -> None:
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            closed.append(True)

        async def call(self, method, **_params):
            assert method == "Network.enable"
            raise BrowserSessionError(page.PAGE_CHECK_FAILED)

    monkeypatch.setattr(page, "Requests", REAL_REQUESTS)
    monkeypatch.setattr(browser_login_requests, "CdpClient", Failing)
    text = await fill.fill_saved_login(THREAD, world.login_id)
    assert text == fill.REFUSED["page"].format(site=SITE)
    assert closed == [True] and "read" not in world.steps and not world.typed
    _never_shown(world, caplog, text)


@pytest.mark.asyncio
@pytest.mark.parametrize("refusal", ["no_field", "http_frame", "frame_origin", "form_action", "insecure_action"])
async def test_a_form_that_fails_a_check_is_refused_with_a_fixed_line_before_anything_is_read(world, refusal):
    world.form = refusal
    text = await fill.fill_saved_login(THREAD, world.login_id)
    assert text == fill.REFUSED[refusal].format(site=SITE, username=USER)
    assert "read" not in world.steps and "mark" not in world.steps and not world.typed


@pytest.mark.asyncio
async def test_no_open_browser_fills_nothing(world, monkeypatch):
    async def closed(*_args, **_kwargs):
        raise BrowserSessionError("the browser is no longer open")

    monkeypatch.setattr(world.owner, "_admit", closed)
    assert await fill.fill_saved_login(THREAD, world.login_id) == fill.NO_BROWSER


# find_form: the frame and form checks, with the isolated-world script's answer faked per frame.
class FrameCdp:
    """A page whose frames all run in its own process; every frame element shows unless `hidden` names it."""

    def __init__(self, frames: list[tuple[str, dict]], hidden: frozenset[str] = frozenset()) -> None:
        self.frames, self.hidden = frames, hidden
        self.attached: list[dict] = []
        self.session_id: str | None = None
        self.parents: dict[int, int] = {}
        self.found: dict[int, object] = {}

    def session_parents(self, _session_id):
        return {}

    async def call_in(self, _session_id, method, **params):
        return await self.call(method, **params)

    async def call(self, method, **params):
        if method in {"Inspector.enable", "Target.setAutoAttach"}:
            return {}
        if method == "DOM.getFrameOwner":
            return {"backendNodeId": int(params["frameId"][1:]) + 1}
        if method == "DOM.resolveNode":
            return {"object": {"objectId": str(params["backendNodeId"])}}
        if method == "Runtime.callFunctionOn":  # the frame element's shown test (browser_shown)
            assert SHOWN in params["functionDeclaration"]
            return {"result": {"value": f"F{int(params['objectId']) - 1}" not in self.hidden}}
        if method == "Page.getFrameTree":
            (origin, _), *children = self.frames
            child = [{"frame": {"id": f"F{i}", "securityOrigin": o}} for i, (o, _) in enumerate(children, 1)]
            return {"frameTree": {"frame": {"id": "F0", "securityOrigin": origin}, "childFrames": child}}
        if method == "Page.createIsolatedWorld":
            return {"executionContextId": int(params["frameId"][1:]) + 100}
        if method == "Runtime.evaluate":
            return {"result": {"value": self.frames[params["contextId"] - 100][1]}}
        raise AssertionError(method)


ONE = {"passwords": 1, "form": True, "user": True, "action": "https://example.com/session", "method": "post"}


@pytest.mark.asyncio
@pytest.mark.parametrize(("frames", "expected"), [
    ([("https://example.com", ONE)], page.SignInForm(100, True)),
    ([("https://example.com", {**ONE, "fresh": True})], page.SignInForm(100, True, new_password=True)),
    ([("https://example.com", {"passwords": 0}), ("https://example.com", ONE)], page.SignInForm(101, False)),
    ([("https://example.com", {"passwords": 0})], "no_field"),
    ([("https://example.com", ONE), ("https://example.com", ONE)], "no_field"),
    ([("http://example.com", ONE)], "http_frame"),
    ([("https://login.example.com", ONE)], "frame_origin"),
    ([("https://example.net", ONE)], "frame_origin"),
    ([("https://example.com", {**ONE, "action": "https://collect.example.net/p"})], "form_action"),
    ([("https://example.com", {**ONE, "action": "http://example.com/session"})], "insecure_action"),
    ([("https://example.com", {**ONE, "action": "http://login.example.com/session"})], "insecure_action"),
    ([("https://example.com", {**ONE, "action": "http://example.net/session"})], "form_action"),
    ([("https://example.com", {**ONE, "action": "javascript:void(0)"})], "form_action"),
    # Every place the form can send, one per line: any one elsewhere refuses it, another site before an insecure one.
    ([("https://example.com", {**ONE, "action": "https://example.com/session\nhttps://example.com/reset"})],
     page.SignInForm(100, True)),
    ([("https://example.com", {**ONE, "action": "https://example.com/session\nhttps://collect.example.net/p"})],
     "form_action"),
    ([("https://example.com", {**ONE, "action": "http://example.com/session\nhttps://collect.example.net/p"})],
     "form_action"),
    ([("https://example.com", {**ONE, "action": "https://example.com/session\nhttp://example.com/session"})],
     "insecure_action"),
    ([("https://example.com", {**ONE, "method": "get"})], "get_form"),
    ([("https://example.com", {**ONE, "method": "dialog"})], page.SignInForm(100, True)),
    ([("https://example.com", {**ONE, "action": "https://example.net/p", "method": "get"})], "form_action"),
    ([("https://example.com", {**ONE, "form": False, "action": "", "method": ""})], page.SignInForm(100, True)),
])
async def test_the_field_must_be_in_an_https_frame_of_the_saved_site_and_its_form_must_send_there(frames, expected):
    assert await page.find_form(FrameCdp(frames), SITE, saved_logins.normalized_site) == expected


@pytest.mark.asyncio
async def test_a_field_in_a_frame_whose_element_doesnt_show_is_refused():
    frames = [("https://example.com", {"passwords": 0}), ("https://example.com", ONE)]
    cdp = FrameCdp(frames, hidden=frozenset({"F1"}))
    assert await page.find_form(cdp, SITE, saved_logins.normalized_site) == "hidden_frame"
    assert "hidden_frame" in fill.REFUSED


def _settle_by_its_own_sleeps(monkeypatch) -> None:
    """Fast timings on a clock that only _settled's own sleeps move, so how fast the machine runs decides nothing.

    A probe gets no time limit here; test_a_settle_probe_that_never_answers_ends_at_the_settle_limit covers that one.
    """
    now = [0.0]

    async def sleep(delay):
        now[0] += delay
        await asyncio.sleep(0)

    monkeypatch.setattr(browser_step_lifecycle, "REPROBE_AFTER_INPUT", 0.01)
    monkeypatch.setattr(browser_step_lifecycle, "REPROBE_EVERY", 0.03)
    monkeypatch.setattr(fill, "SETTLE_LIMIT", 0.3)
    monkeypatch.setattr(fill, "asyncio", SimpleNamespace(sleep=sleep, timeout=lambda _delay: contextlib.nullcontext(),
                                                       get_running_loop=lambda: SimpleNamespace(time=lambda: now[0])))


# _settled: the password step's settle, with the page's probes and requests faked.
@pytest.mark.asyncio
@pytest.mark.parametrize(("probes", "requests_seen", "expected", "sites"), [
    ([("L1", "example.com", True)] * 2 + [("L2", "example.com", False)] * 9, 1, "signed_in", set()),
    ([("L1", "example.com", True)] * 12, 1, "rejected", set()),
    ([("L1", "example.com", True)] * 2 + [("L2", "example.com", True)] * 9, 1, "rejected", set()),
    ([("L1", "example.com", True)] * 40, 0, "unknown", set()),
    ([("L1", "example.com", True)] * 2 + [("L2", "idp.example.net", False)] * 9, 1, "unknown", set()),
    # The sign-in was in a frame of example.com on a shop.example.net page, and the tab lands back on the shop.
    ([("L1", "example.net", True)] * 2 + [("L2", "shop.example.net", False)] * 9, 1, "signed_in", {"example.net"}),
    ([("L1", "example.net", True)] * 2 + [("L2", "shop.example.org", False)] * 9, 1, "unknown", {"example.net"}),
])
async def test_the_result_waits_for_the_page_to_settle_as_the_password_step_does(monkeypatch, probes, requests_seen, expected,
                                                                                 sites):
    _settle_by_its_own_sleeps(monkeypatch)
    pending = list(probes)

    async def probe(_endpoint, _known):
        visit, host, shown = pending.pop(0) if len(pending) > 1 else pending[0]
        return browser_cdp.PasswordProbe(visit, host, frozenset({1}) if shown else frozenset(), "T1",
                                         present_nodes=frozenset(), shown_nodes=frozenset({1}) if shown else frozenset())

    monkeypatch.setattr(browser_cdp, "page_password_probe", probe)
    tracker = page.Requests("example.com")
    tracker.seen = requests_seen
    assert await fill._settled(ENDPOINT, "example.com", tracker, frozenset(sites)) == expected


def _sent(tracker: page.Requests, request: str, now: float, kind: str = "XHR", method: str = "POST",
          url: str = "https://login.example.com/session", loader: str | None = None) -> None:
    params = {"requestId": request, "type": kind, "request": {"url": url, "method": method}}
    if loader is not None:
        params["loaderId"] = loader
    tracker.note({"method": "Network.requestWillBeSent", "params": params}, now)


def _answered(tracker: page.Requests, request: str, now: float) -> None:
    tracker.note({"method": "Network.responseReceived", "params": {"requestId": request}}, now)


def _finished(tracker: page.Requests, request: str, now: float) -> None:
    tracker.note({"method": "Network.loadingFinished", "params": {"requestId": request}}, now)


def test_only_sign_in_requests_started_since_the_submit_count_and_stay_open_until_they_finish():
    tracker = page.Requests("example.com")
    _sent(tracker, "poll", 9.0)
    tracker.submitted(10.0)
    _sent(tracker, "sign-in", 10.5)
    _sent(tracker, "image", 10.5, kind="Image")
    assert tracker.seen == 1 and tracker.open_since_submit()
    # However long it has been open: no time turns a sign-in request into background traffic.
    _finished(tracker, "sign-in", 500.0)
    assert not tracker.open_since_submit()
    assert tracker.seen == 1


def test_an_answered_request_the_fill_page_sent_stops_holding_the_result_once_the_page_has_moved_on():
    """Chrome may never report the end of the body of a script's sign-in request whose page then goes to the
    next page. One its server hasn't answered yet still holds the result, so a slow server is never read as
    a rejected password."""
    tracker = page.Requests("example.com", "fill-doc")
    tracker.submitted(10.0)
    _sent(tracker, "fetch", 10.5, kind="Fetch", loader="fill-doc")
    assert tracker.seen == 1
    # Still in flight (a keepalive the script didn't await before leaving): it holds, wherever the main frame is.
    for visit in ("fill-doc", "", "next-doc"):
        assert tracker.open_since_submit(visit), visit
    _answered(tracker, "fetch", 10.8)
    assert tracker.open_since_submit("fill-doc") and tracker.open_since_submit("")
    assert not tracker.open_since_submit("next-doc")
    # A navigation's own POST carries the new document's loader id, and a frame's request its frame's: both still
    # hold the result until they finish, wherever the main frame is.
    _sent(tracker, "form-post", 10.6, kind="Document", loader="next-doc")
    _sent(tracker, "frame", 10.7, loader="frame-doc")
    for request in ("form-post", "frame"):
        assert tracker.open_since_submit("fill-doc") and tracker.open_since_submit("next-doc")
        _finished(tracker, request, 11.0)
    assert not tracker.open_since_submit("next-doc")
    # With no fill document known, nothing is let go.
    unknown = page.Requests("example.com")
    unknown.submitted(10.0)
    _sent(unknown, "fetch", 10.5, kind="Fetch", loader="fill-doc")
    _answered(unknown, "fetch", 10.8)
    assert unknown.open_since_submit("next-doc")


def test_a_finished_request_leaves_nothing_behind_and_a_response_to_an_unwatched_request_is_ignored():
    tracker = page.Requests("example.com", "fill-doc")
    tracker.submitted(10.0)
    _answered(tracker, "stray", 10.2)
    _sent(tracker, "fetch", 10.5, kind="Fetch", loader="fill-doc")
    _answered(tracker, "fetch", 10.8)
    _finished(tracker, "fetch", 11.0)
    assert not tracker.open_since_submit("next-doc")
    assert vars(tracker)["_answered"] == set() and vars(tracker)["_open"] == {}


# Analytics, a captcha, the page's own reads: none of them is the form's POST to the saved site.
NOT_SIGN_IN = {
    "same_site_get": {"method": "GET", "url": "https://example.com/api/poll"},
    "other_site_post": {"url": "https://analytics.example.net/collect"},
    "captcha_post": {"url": "https://captcha.example.org/verify"},
    "lookalike_post": {"url": "https://example.com.example.net/login"},
    "no_url": {"url": ""},
}


@pytest.mark.parametrize("request_shape", sorted(NOT_SIGN_IN))
def test_only_a_post_to_the_saved_sites_domain_is_a_sign_in_request(request_shape):
    tracker = page.Requests("example.com")
    tracker.submitted(10.0)
    _sent(tracker, "other", 10.5, **NOT_SIGN_IN[request_shape])
    assert tracker.seen == 0 and not tracker.open_since_submit()
    _sent(tracker, "sign-in", 10.6, url="https://example.com/login")
    assert tracker.seen == 1 and tracker.open_since_submit()
    # Nothing of a request's URL is kept: only the comparison's answer.
    assert "example.net" not in repr(vars(tracker)) and "/login" not in repr(vars(tracker))


@pytest.mark.asyncio
@pytest.mark.parametrize("request_shape", sorted(NOT_SIGN_IN))
async def test_a_request_that_isnt_the_sign_in_never_makes_the_result_rejected(monkeypatch, request_shape):
    """The submit never reached the site (an empty required field, a client check, a waiting captcha)."""
    tracker = page.Requests("example.com")
    now = asyncio.get_running_loop().time()
    tracker.submitted(now)
    _sent(tracker, "other", now, **NOT_SIGN_IN[request_shape])
    _finished(tracker, "other", now)
    assert await _settle(monkeypatch, tracker, [("L1", "example.com", True)]) == "unknown"


@pytest.mark.asyncio
async def test_a_finished_post_to_the_saved_site_with_the_field_still_showing_is_rejected(monkeypatch):
    tracker = page.Requests("example.com")
    now = asyncio.get_running_loop().time()
    tracker.submitted(now)
    _sent(tracker, "sign-in", now, url="https://example.com/login")
    _finished(tracker, "sign-in", now)
    assert await _settle(monkeypatch, tracker, [("L1", "example.com", True)]) == "rejected"


async def _settle(monkeypatch, tracker: page.Requests, probes, on_probe=None) -> str:
    """_settled with fast timings; `on_probe(count, tracker, now)` runs before each probe answers."""
    _settle_by_its_own_sleeps(monkeypatch)
    pending, count = list(probes), [0]

    async def probe(_endpoint, _known):
        count[0] += 1
        if on_probe is not None:
            on_probe(count[0], tracker, asyncio.get_running_loop().time())
        visit, host, shown = pending.pop(0) if len(pending) > 1 else pending[0]
        return browser_cdp.PasswordProbe(visit, host, frozenset({1}) if shown else frozenset(), "T1",
                                         present_nodes=frozenset(), shown_nodes=frozenset({1}) if shown else frozenset())

    monkeypatch.setattr(browser_cdp, "page_password_probe", probe)
    return await fill._settled(ENDPOINT, "example.com", tracker)


def _submitted_with_sign_in_request() -> page.Requests:
    tracker = page.Requests("example.com")
    now = asyncio.get_running_loop().time()
    tracker.submitted(now)
    _sent(tracker, "sign-in", now)
    return tracker


@pytest.mark.asyncio
@pytest.mark.parametrize("shown", [True, False])
async def test_a_sign_in_request_still_open_at_the_limit_leaves_the_result_unknown(monkeypatch, shown):
    """Whether or not the password field still shows: a page that would read signed in waits on it too."""
    tracker = _submitted_with_sign_in_request()
    assert await _settle(monkeypatch, tracker, [("L1", "example.com", shown)]) == "unknown"


@pytest.mark.asyncio
@pytest.mark.parametrize(("shown", "expected"), [(True, "rejected"), (False, "signed_in")])
async def test_a_sign_in_request_that_finishes_lets_the_page_decide(monkeypatch, shown, expected):
    tracker = _submitted_with_sign_in_request()

    def answer_on_the_third_probe(count, held, now):
        if count == 3:
            _finished(held, "sign-in", now)

    assert await _settle(monkeypatch, tracker, [("L1", "example.com", shown)], answer_on_the_third_probe) == expected


@pytest.mark.asyncio
@pytest.mark.parametrize(("shown", "expected"), [(True, "rejected"), (False, "signed_in")])
async def test_a_request_the_page_started_before_the_submit_doesnt_hold_the_result(monkeypatch, shown, expected):
    tracker = page.Requests("example.com")
    now = asyncio.get_running_loop().time()
    _sent(tracker, "poll", now - 1)
    tracker.submitted(now)
    _sent(tracker, "sign-in", now)
    _finished(tracker, "sign-in", now)
    assert await _settle(monkeypatch, tracker, [("L1", "example.com", shown)]) == expected


@pytest.mark.asyncio
async def test_a_slow_correct_sign_in_marks_nothing_out_of_date_and_records_unknown_once(world, monkeypatch, caplog):
    """The sign-in request is still open at the settle limit: neither result is recorded, only fill_unknown."""
    called = _results(monkeypatch)

    class SlowServer(REAL_REQUESTS):
        async def start(self, _endpoint):
            return None

        async def stop(self):
            return None

        def submitted(self, now):
            super().submitted(now)
            _sent(self, "sign-in", now)

    monkeypatch.setattr(page, "Requests", SlowServer)
    monkeypatch.setattr(fill, "_settled", REAL_SETTLED)
    monkeypatch.setattr(browser_step_lifecycle, "REPROBE_AFTER_INPUT", 0.01)
    monkeypatch.setattr(browser_step_lifecycle, "REPROBE_EVERY", 0.03)
    monkeypatch.setattr(fill, "SETTLE_LIMIT", 0.3)

    async def probe(_endpoint, _known):
        # The sign-in page still shows its password field: only the open request keeps this from 'rejected'.
        return browser_cdp.PasswordProbe("L1", "example.com", frozenset({1}), "T1", present_nodes=frozenset(), shown_nodes=frozenset({1}))

    monkeypatch.setattr(browser_cdp, "page_password_probe", probe)
    text = await fill.fill_saved_login(THREAD, world.login_id)
    assert text == fill.UNKNOWN.format(site=SITE, username=USER)
    assert called == ["fill_unknown"]
    assert saved_logins.get_login(world.login_id).status != saved_logins.STATUS_OUT_OF_DATE
    assert world.owner.declared == [] and world.typed
    _never_shown(world, caplog, text)


@pytest.mark.asyncio
async def test_an_analytics_post_after_the_submit_marks_nothing_out_of_date(world, monkeypatch, caplog):
    """The field still shows and a request to another site finished: the result is unknown, never rejected."""
    called = _results(monkeypatch)

    class Analytics(REAL_REQUESTS):
        async def start(self, _endpoint):
            return None

        async def stop(self):
            return None

        def submitted(self, now):
            super().submitted(now)
            _sent(self, "beacon", now, url="https://analytics.example.net/collect")
            _finished(self, "beacon", now)

    monkeypatch.setattr(page, "Requests", Analytics)
    monkeypatch.setattr(fill, "_settled", REAL_SETTLED)
    monkeypatch.setattr(browser_step_lifecycle, "REPROBE_AFTER_INPUT", 0.01)
    monkeypatch.setattr(browser_step_lifecycle, "REPROBE_EVERY", 0.03)
    monkeypatch.setattr(fill, "SETTLE_LIMIT", 0.3)

    async def probe(_endpoint, _known):
        return browser_cdp.PasswordProbe("L1", "example.com", frozenset({1}), "T1", present_nodes=frozenset(), shown_nodes=frozenset({1}))

    monkeypatch.setattr(browser_cdp, "page_password_probe", probe)
    text = await fill.fill_saved_login(THREAD, world.login_id)
    assert text == fill.UNKNOWN.format(site=SITE, username=USER)
    assert called == ["fill_unknown"]
    assert saved_logins.get_login(world.login_id).status != saved_logins.STATUS_OUT_OF_DATE
    assert world.owner.declared == []
    _never_shown(world, caplog, text)


# A page that stops answering: the fill ends by its deadline, frees the browser's command lock, and a reply
# that would come later is never read into the result.
@pytest.mark.asyncio
@pytest.mark.parametrize(("hung", "expected"), [
    ("linked_windows", "page"), ("find_form", "page"), ("type_values", "uncertain"), ("submit", "uncertain"),
])
async def test_a_page_that_never_answers_ends_the_fill_and_frees_the_lock(world, monkeypatch, caplog, hung, expected):
    monkeypatch.setattr(fill, "COMMAND_TIMEOUT", 0.05)
    called = _results(monkeypatch)
    waits: list[str] = []

    async def never(*_args):
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            waits.append("stopped")
            raise
        return "typed"

    monkeypatch.setattr(page, hung, never)
    async with asyncio.timeout(5):
        text = await fill.fill_saved_login(THREAD, world.login_id)
    assert text == fill.REFUSED[expected].format(site=SITE, username=USER)
    assert waits == ["stopped"] and not world.owner.runtime.action_lock.locked()
    # Once typing began, the end still records its one unknown row; before it, nothing was read or recorded.
    assert called == (["fill_unknown"] if expected == "uncertain" else [])
    assert ("read" in world.steps) == (expected == "uncertain")
    assert "TimeoutError" in caplog.text
    _never_shown(world, caplog, text)


@pytest.mark.asyncio
async def test_a_settle_probe_that_never_answers_ends_at_the_settle_limit(monkeypatch):
    monkeypatch.setattr(browser_step_lifecycle, "REPROBE_AFTER_INPUT", 0.01)
    monkeypatch.setattr(fill, "SETTLE_LIMIT", 0.2)
    stopped: list[bool] = []

    async def never(_endpoint, _known):
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            stopped.append(True)
            raise

    monkeypatch.setattr(browser_cdp, "page_password_probe", never)
    tracker = page.Requests("example.com")
    async with asyncio.timeout(5):
        assert await fill._settled(ENDPOINT, "example.com", tracker) == "unknown"
    assert stopped == [True]
