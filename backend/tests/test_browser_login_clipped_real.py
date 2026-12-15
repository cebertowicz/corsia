"""A sign-in that keeps its password field in the page but out of sight, on real Chrome: offered, saved, filled.

The shape: a page on 127.0.0.1:P embeds a sign-in frame from another site (localhost:P). The frame asks for the email
first; its password field is in the document from the start, laid out inside a wrapper 0 px high with overflow
hidden. Continue opens the wrapper. Signing in clears the field, closes the wrapper again and shows a verification
screen, whose clicks are the person's too. No <form> element.

The person signs in alone through the pane's input hook (no agent command after the page opens), and again after an
agent's snapshot. The offer is read the way the pane reads it (saved_login_offers.pending_offer, polled while the
pane's re-probe settles the step) and saved. Then an agent's saved-login fill finds no field on the email page, and
fills only the shown password field once the agent itself has typed the email and pressed Continue. With no submit
button in the frame, the fill sends the sign-in with Enter only while the top page's focus is on the frame; the result
is recorded, so a wrong saved password marks the login out of date.

Runs only when CORSIA_TEST_CHROME names a Chrome or Chromium binary (as test_browser_login_frames_real.py). The
fixture origins are plain http, so the test admits exactly them through the https checks of capture, the offer
holder and the fill; every other step is the product's own. CI runs this file in browser-native.yml.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import statistics
import time
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from urllib.parse import parse_qs, urlsplit

import pytest

import infra.saved_login_fills as fills
import infra.saved_login_scope as fill_scope
from auth_fixtures import OWNER_USER as PERSON
from host_access import browser_cdp, browser_control, browser_login_capture as capture, browser_login_page as page
from host_access import browser_login_fill as login_fill
from host_access import browser_pane, browser_steps, browser_step_lifecycle as lifecycle
from host_access.browser_domain import registrable_domain
from host_access.browser_session_state import COMMAND_TIMEOUT
from infra import saved_login_offers, saved_logins
from infra.database import get_db
from tests.test_browser_frame_password_real import CHROME, _chrome, _until
from tests.test_browser_login_frames_real import _frame_eval, _landed
from tests.test_browser_shared_e2e import _quiet_password_steps

pytestmark = [pytest.mark.integration, pytest.mark.skipif(not CHROME, reason="set CORSIA_TEST_CHROME to a Chrome binary")]

THREAD = "clipped-thread"
KEY = saved_login_offers.session_key(THREAD, "session-1")
ACCOUNT = "person@example.com"
# What the person types, or what a fill types: a unique value that must reach the offer or the field and nowhere else.
MARKER = "zq-marker-0c7e5b19-only-in-the-offer"
# A password the fixture's site refuses: it sends the request, then keeps the password field shown and empty.
WRONG = "zq-wrong-4d2a91e6-refused-by-the-site"
_BOX = "display:block;width:200px;height:24px"

SIGN_IN = f"""<!doctype html><title>Sign in</title><body style="margin:0">
<input id=user type=text autocomplete="username webauthn" style="{_BOX}">
<div id=wrap style="height:0;overflow:hidden"><input id=pw type=password autocomplete=current-password tabindex=-1
style="{_BOX}"></div>
<button id=go type=button style="{_BOX}">Continue</button>
<div id=verify hidden><input id=code type=text style="{_BOX}"><button id=trust type=button style="{_BOX}">Trust</button>
<button id=done type=button style="{_BOX}">Done</button></div>
<script>
let stage = 'email';
const next = () => {{
  if (stage === 'email') {{ wrap.style.height = 'auto'; stage = 'password'; return; }}
  fetch('/signin', {{method: 'POST', body: new URLSearchParams({{user: user.value, pw: pw.value}})}});
  if (pw.value === {json.dumps(WRONG)}) {{ pw.value = ''; return; }}
  pw.value = ''; wrap.style.height = '0'; user.style.display = 'none'; go.style.display = 'none'; verify.hidden = false;
}};
go.addEventListener('click', next);
// Enter in the password field signs in, as on sign-ins with no <form> and no submit button.
pw.addEventListener('keydown', e => {{ if (e.key === 'Enter') next(); }});
done.addEventListener('click', () => parent.postMessage('signed-in', '*'));
</script>"""
WELCOME = "<!doctype html><title>Welcome</title><p>Signed in</p>"


@contextmanager
def _site():
    """The page on 127.0.0.1:P and its sign-in frame on localhost:P: two sites, so Chrome runs the frame apart."""
    posts: list[dict] = []
    pages = {"/signin.html": SIGN_IN, "/welcome.html": WELCOME}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802 - BaseHTTPRequestHandler protocol name
            body = pages.get(urlsplit(self.path).path)
            self.send_response(200 if body else 404)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write((body or "").encode())

        def do_POST(self):  # noqa: N802 - BaseHTTPRequestHandler protocol name
            posts.append(parse_qs(self.rfile.read(int(self.headers.get("Content-Length", "0"))).decode()))
            self.send_response(204)
            self.end_headers()

        def log_message(self, *_args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    Thread(target=server.serve_forever, daemon=True).start()
    top, frame = f"http://127.0.0.1:{server.server_port}", f"http://localhost:{server.server_port}"
    pages["/top.html"] = (f'<!doctype html><title>Shop</title><iframe id=f src="{frame}/signin.html" style="border:0;'
                          'width:400px;height:300px"></iframe><script>addEventListener("message", () => {'
                          ' location.href = "/welcome.html"; })</script>')
    try:
        yield top, frame, posts
    finally:
        server.shutdown()


def _https(origin: str) -> str:
    return origin.replace("http://", "https://", 1)


@pytest.fixture
def clipped(monkeypatch, isolated_db, tmp_path):
    """The fixture site admitted as https, the lifecycle's plan writes recorded, and a clean step and capture state."""
    root = tmp_path / "state"
    root.mkdir()
    monkeypatch.setattr("infra.config.STATE_ROOT", root)
    _quiet_password_steps(monkeypatch, [])
    with _site() as (top, frame, posts):
        admitted = (top, frame)
        real_https = page.https_url
        monkeypatch.setattr(page, "https_url", lambda url: url.replace("http://", "https://", 1)
                            if isinstance(url, str) and url.startswith(admitted) else real_https(url))
        monkeypatch.setattr(capture, "_secure_site", lambda site: site in admitted)
        for name in ("offer_login", "note_username"):
            real = getattr(saved_login_offers, name)
            monkeypatch.setattr(saved_login_offers, name, lambda key, site, *rest, _real=real, **kwargs:
                                _real(key, _https(site) if site in admitted else site, *rest, **kwargs))
        monkeypatch.setattr(browser_pane, "session_identity", lambda _thread: "session-1")
        _clear()
        try:
            yield top, frame, posts
        finally:
            for step in list(lifecycle._steps.values()):
                lifecycle._stop_reprobe(step)
            saved_login_offers.drop_thread(THREAD)
            _clear()


def _clear() -> None:
    for held in (lifecycle._steps, lifecycle._answers, lifecycle._sessions, lifecycle._probe_locks,
                 browser_control._guarded_visits):
        held.pop(THREAD, None)
    capture._reset_for_tests()


class Person:
    """The person at the pane: each input goes through the pane's capture hook, then to the page, as the stream does."""

    def __init__(self, endpoint: str, frame: str) -> None:
        self.endpoint, self.frame = endpoint, frame

    async def _send(self, kind: str, event: dict) -> None:
        await browser_pane.before_person_input(THREAD, kind, event, "pane")
        dispatch = browser_cdp.dispatch_mouse_event if kind == "input_mouse" else browser_cdp.dispatch_key_event
        await dispatch(self.endpoint, event)
        browser_control.person_input(THREAD)

    async def click(self, element: str) -> None:
        async with browser_cdp.CdpClient(self.endpoint) as cdp:
            frame = (await cdp.call("Runtime.evaluate", returnByValue=True, expression=(
                "(() => { const b = f.getBoundingClientRect(); return {x: b.x, y: b.y}; })()")))["result"]["value"]
        inner = await _frame_eval(self.endpoint, self.frame, f"(() => {{ const b = {element}.getBoundingClientRect();"
                                  " return {x: b.x + b.width / 2, y: b.y + b.height / 2}; })()")
        x, y = frame["x"] + inner["x"], frame["y"] + inner["y"]
        for kind, button, count in (("mouseMoved", "none", 0), ("mousePressed", "left", 1), ("mouseReleased", "left", 1)):
            await self._send("input_mouse", {"eventType": kind, "x": x, "y": y, "button": button, "clickCount": count})

    async def type(self, text: str) -> None:
        for letter in text:
            for kind in ("keyDown", "keyUp"):
                key_code = ord(letter.upper()) if letter.isalnum() else 0
                await self._send("input_keyboard", {"eventType": kind, "key": letter, "code": "", "keyCode": key_code,
                                                    "text": letter if kind == "keyDown" else "", "modifiers": 0})


def _pane(endpoint: str):
    """Connect a pane as browser_stream does (its probe of the page and its session); return its page resolver."""
    async def probe(known):
        return await browser_cdp.page_password_probe(endpoint, known)

    browser_control.pane_connected(THREAD, "pane", None, probe, session=lambda: "session-1")

    async def pane_endpoint(_thread, _token, _error):
        return endpoint

    return pane_endpoint


async def _shows(endpoint: str, frame: str, expression: str) -> bool | None:
    try:
        return True if await _frame_eval(endpoint, frame, expression) else None
    except (AssertionError, OSError, KeyError):
        return None


async def _agent_snapshot(endpoint: str) -> browser_control.PageAccess:
    """An agent's snapshot through its page guard (browser_control), with the agent's own probe of the page."""
    async def probe(known):
        return await browser_cdp.page_password_probe(endpoint, known)

    return await browser_control.check_page_access(THREAD, probe, ("snapshot", "-i"), session="session-1")


def _report(timings: list[float]) -> dict:
    figures = {"person submits": len(timings), "median ms": round(statistics.median(timings) * 1000, 1),
               "max ms": round(max(timings) * 1000, 1), "capture deadline ms": capture.CAPTURE_TIMEOUT * 1000}
    print(f"SUBMIT_PROBE {json.dumps(figures, sort_keys=True)}")
    if summary := os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(summary, "a", encoding="utf-8") as out:
            out.write("\n#### Person-submit page check (clipped sign-in)\n\n| Figure | Value |\n|---|---|\n")
            out.writelines(f"| {key} | {value} |\n" for key, value in figures.items())
    return figures


@pytest.fixture
def clipped_owner(isolated_db):
    db = get_db()
    db.execute("INSERT INTO threads (id,user_id,model,created_at,updated_at) VALUES (?,?,'m','t','t')", (THREAD, PERSON))
    db.commit()


@pytest.mark.asyncio
@pytest.mark.parametrize("agent_first", [False, True], ids=["person-alone", "after-agent-snapshot"])
async def test_a_sign_in_with_a_clipped_password_field_is_offered_and_saved(clipped, clipped_owner, monkeypatch, caplog, agent_first):
    caplog.set_level(logging.DEBUG)
    top, frame, posts = clipped
    timings: list[float] = []
    real_open = browser_pane._open_submit_step

    async def timed(thread_id):
        started = time.perf_counter()
        try:
            await real_open(thread_id)
        finally:
            timings.append(time.perf_counter() - started)

    monkeypatch.setattr(browser_pane, "_open_submit_step", timed)
    with _chrome(f"{top}/top.html") as endpoint:
        monkeypatch.setattr(browser_pane, "_page_endpoint", _pane(endpoint))
        try:
            offer = await _sign_in(endpoint, frame, agent_first)
        finally:
            browser_control.pane_disconnected(THREAD, "pane")
    assert saved_login_offers.pending_offer(KEY) == offer
    login_id = await asyncio.to_thread(saved_login_offers.save_offer, KEY, offer.offer_id, saved_by=PERSON, selection={'everyone': False, 'projects': [], 'outside': True, 'agents': []})
    saved = await asyncio.to_thread(saved_logins.get_login, login_id)
    assert (saved.site, saved.username) == (_https(frame), ACCOUNT)
    assert posts == [{"user": [ACCOUNT], "pw": [MARKER]}]
    assert MARKER not in caplog.text and MARKER not in repr(capture._threads)
    figures = _report(timings)
    assert figures["max ms"] < figures["capture deadline ms"]


async def _sign_in(endpoint: str, frame: str, agent_first: bool):
    """The person's sign-in at the pane, with no agent command after the page opens unless agent_first."""
    await _until(lambda: _shows(endpoint, frame, "document.readyState === 'complete' && !!window.pw"))
    if agent_first:
        # The email page has a password field the person can't see: no step, and the agent's guard still holds.
        access = await _agent_snapshot(endpoint)
        assert access.filled_field_visit and browser_steps.password_step(THREAD) is None
    person = Person(endpoint, frame)
    await person.click("user")
    await person.type(ACCOUNT)
    await person.click("go")
    assert browser_steps.password_step(THREAD) is None
    await _until(lambda: _shows(endpoint, frame, "wrap.getBoundingClientRect().height > 0"))
    await person.click("pw")
    assert browser_steps.password_step(THREAD) is not None
    await person.type(MARKER)
    await person.click("go")
    # The pane's re-probe sees the field clipped again, settles the step and confirms the offer.
    offer = await _until(lambda: _offered())
    assert (offer.site, offer.username) == (_https(frame), ACCOUNT)
    await person.click("code")
    await person.type("123456")
    await person.click("trust")
    await person.click("done")
    await _until(lambda: _landed(endpoint, "/welcome.html"))
    return offer


async def _offered():
    return saved_login_offers.pending_offer(KEY)


@pytest.mark.asyncio
async def test_the_fill_skips_the_clipped_field_and_fills_it_once_shown(clipped):
    """Email page: no field to fill. The agent types the email and presses Continue; the fill types only there."""
    top, frame, posts = clipped
    with _chrome(f"{top}/top.html") as endpoint:
        await _until(lambda: _shows(endpoint, frame, "document.readyState === 'complete' && !!window.pw"))
        assert (await _agent_snapshot(endpoint)).filled_field_visit
        async with browser_cdp.CdpClient(endpoint) as cdp:
            assert await page.find_form(cdp, _https(frame), saved_logins.normalized_site) == "no_field"
        assert await _frame_eval(endpoint, frame, "pw.value") == ""
        await _frame_eval(endpoint, frame, f"user.value = {json.dumps(ACCOUNT)}; go.click(); true")
        await _until(lambda: _shows(endpoint, frame, "wrap.getBoundingClientRect().height > 0"))
        async with browser_cdp.CdpClient(endpoint) as cdp:
            form = await page.find_form(cdp, _https(frame), saved_logins.normalized_site)
            assert isinstance(form, page.SignInForm) and form.top is False, form
            assert await page.type_values(cdp, form, ACCOUNT, MARKER) == "typed"
        assert await _frame_eval(endpoint, frame, "[user.value, pw.value]") == [ACCOUNT, MARKER]
    assert posts == []


class _Owner:
    """The browser's owner as the fill's result needs it: the person's sign-in step is declared and recorded."""

    def __init__(self) -> None:
        self.steps: list[str] = []

    async def declare_person_step(self, _thread: str, text: str) -> None:
        self.steps.append(text)


def _granted(frame: str, saved: str) -> saved_logins.SavedLogin:
    """A login saved for the frame's site with `saved` as its value, and the person's timed grant for THREAD."""
    db = get_db()
    db.execute("INSERT INTO threads (id,user_id,title,spawned_by,created_at,updated_at) VALUES (?,?,?,?,?,?)",
               (THREAD, PERSON, "Agent", None, "t", "t"))
    db.commit()
    db.close()
    login_id = saved_logins.save_login(site=_https(frame), username=ACCOUNT, password=saved, saved_by=PERSON)
    row = fills.request_fill(THREAD, login_id)
    fills.approve_fill(row["id"], user_id=PERSON, revision=row["revision"], application_hash=row["application_hash"],
                       duration_seconds=600)
    return saved_logins.get_login(login_id)


async def _agent_fill(endpoint: str, frame: str, login: saved_logins.SavedLogin) -> str:
    """The agent types the email and presses Continue, then the saved-login fill runs on the page as it is."""
    await _until(lambda: _shows(endpoint, frame, "document.readyState === 'complete' && !!window.pw"))
    await _frame_eval(endpoint, frame, f"user.value = {json.dumps(ACCOUNT)}; go.click(); true")
    await _until(lambda: _shows(endpoint, frame, "wrap.getBoundingClientRect().height > 0"))
    site = saved_logins.normalized_site(login.site)
    domain = registrable_domain(urlsplit(site).hostname or "")
    deadline = asyncio.get_running_loop().time() + COMMAND_TIMEOUT
    async with browser_cdp.CdpClient(endpoint) as cdp:
        tree = await cdp.call("Page.getFrameTree")
        loader = browser_cdp.loader_id(tree)
        page_site = registrable_domain(browser_cdp.main_host(tree))
        return await login_fill._fill_on(cdp, THREAD, login, "session-1", endpoint, loader, domain, deadline, page_site)


@pytest.mark.asyncio
async def test_a_frame_sign_in_with_no_submit_button_is_sent_with_enter_and_signs_in(clipped, monkeypatch, caplog):
    """The fields in another site's frame, with no <form> and no submit button: the fill presses Enter."""
    caplog.set_level(logging.DEBUG)
    top, frame, posts = clipped
    monkeypatch.setattr(fills, "_approvals", {})
    login = _granted(frame, MARKER)
    with _chrome(f"{top}/top.html") as endpoint:
        status = await _agent_fill(endpoint, frame, login)
    result = await login_fill._result(_Owner(), THREAD, login, status)
    assert status == "signed_in"
    assert posts == [{"user": [ACCOUNT], "pw": [MARKER]}]
    assert saved_logins.get_login(login.id).status == saved_logins.STATUS_OK
    assert MARKER not in caplog.text and MARKER not in result


@pytest.mark.asyncio
async def test_a_wrong_saved_password_sent_with_enter_marks_the_login_out_of_date(clipped, monkeypatch, caplog):
    caplog.set_level(logging.DEBUG)
    top, frame, posts = clipped
    monkeypatch.setattr(fills, "_approvals", {})
    login = _granted(frame, WRONG)
    owner = _Owner()
    with _chrome(f"{top}/top.html") as endpoint:
        status = await _agent_fill(endpoint, frame, login)
    result = await login_fill._result(owner, THREAD, login, status)
    assert status == "rejected"
    assert posts == [{"user": [ACCOUNT], "pw": [WRONG]}]
    assert saved_logins.get_login(login.id).status == saved_logins.STATUS_OUT_OF_DATE
    assert not fill_scope.may_fill(THREAD, login.id)
    assert owner.steps and "marked out of date" in result
    assert WRONG not in caplog.text and WRONG not in result


@pytest.mark.asyncio
async def test_enter_is_sent_into_a_frame_only_while_the_top_page_focus_is_on_it(clipped):
    top, frame, _posts = clipped
    with _chrome(f"{top}/top.html") as endpoint:
        await _until(lambda: _shows(endpoint, frame, "document.readyState === 'complete' && !!window.pw"))
        await _frame_eval(endpoint, frame, "go.click(); true")
        await _until(lambda: _shows(endpoint, frame, "wrap.getBoundingClientRect().height > 0"))
        async with browser_cdp.CdpClient(endpoint) as cdp:
            form = await page.find_form(cdp, _https(frame), saved_logins.normalized_site)
            assert isinstance(form, page.SignInForm) and form.top is False and form.frame_id, form
            await _frame_eval(endpoint, frame, "pw.focus(); true")
            assert await page._top_focus_on(cdp, form.frame_id) is True
            await cdp.call("Runtime.evaluate", expression="document.body.tabIndex = 0; document.body.focus()")
            assert await page._top_focus_on(cdp, form.frame_id) is False
            top_id = (await cdp.call("Page.getFrameTree"))["frameTree"]["frame"]["id"]
            assert await page._top_focus_on(cdp, top_id) is False
            assert await page._top_focus_on(cdp, None) is False
