"""Saved logins whose sign-in form sits in a frame, on real Chrome: save it, offer it, fill it, send it.

Runs only when CORSIA_TEST_CHROME names a Chrome or Chromium binary (as test_browser_frame_password_real.py). The page
is on 127.0.0.1:P. Its sign-in frame is either on localhost:P, another site that Chrome runs out of process, or on
127.0.0.1:Q, the same site on another origin, run in the page's own process. Both fixture origins are plain http, so
each test admits exactly those origins through the one https check of capture (_secure_site) and of the fill
(browser_login_page.https_url); every other step is the product's own. CI runs this file in browser-native.yml.
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
import urllib.request
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest

from host_access import browser_cdp, browser_login_capture as capture, browser_login_page as page, browser_steps
from host_access.browser_session_state import BrowserSessionError
from infra import saved_logins
from tests.test_browser_frame_password_real import CHROME, _chrome, _until
from tests.test_browser_login_capture import Holder

pytestmark = [pytest.mark.integration, pytest.mark.skipif(not CHROME, reason="set CORSIA_TEST_CHROME to a Chrome binary")]

THREAD = "frames-thread"
KEY = f"{THREAD}:session-1"
ACCOUNT = "person@example.com"
# What the person types, or what a fill types: a unique value that must reach the offer or the form and nowhere else.
MARKER = "zq-marker-3f9a71c2-only-in-the-form"

LOGIN = """<!doctype html><title>Sign in</title><body style="margin:0">
<form method=post action=/login>
<input id=user name=user type=email autocomplete=username style="display:block;width:160px;height:24px">
<input id=pw name=pw type=password autocomplete=current-password style="display:block;width:160px;height:24px">
<button id=go type=submit>Sign in</button>
</form>"""
USER_FIRST = """<!doctype html><title>Sign in</title><body style="margin:0">
<form method=post action=/next><input id=user name=user type=email autocomplete=username
style="display:block;width:160px;height:24px"><button id=go type=submit>Next</button></form>"""
WELCOME = "<!doctype html><title>Welcome</title><p>Signed in</p>"
BLANK = "<!doctype html><title>Embed</title><p>Nothing to sign in to</p>"
# The frame's answer to a sign-in: it tells the page, which then moves the tab on, as identity frames do (a
# cross-origin frame can't navigate the tab itself without the person's own click).
DONE = "<!doctype html><title>Done</title><script>parent.postMessage('signed-in', '*')</script>"


def _embed(src: str, style: str = "width:400px;height:200px") -> str:
    return (f'<!doctype html><title>Shop</title><p>Shop</p><iframe id=f src="{src}" style="border:0;{style}"></iframe>'
            "<script>addEventListener('message', () => { location.href = '/welcome.html'; })</script>")


@contextmanager
def _sites():
    """The page's site on 127.0.0.1:P (with localhost:P as another site) and a same-site frame origin 127.0.0.1:Q.

    Every POST is recorded as (Host, path, fields); a sign-in lands the whole tab on the page's own site.
    """
    posts: list[tuple[str, str, dict]] = []
    pages: dict[str, str] = {}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802 - BaseHTTPRequestHandler protocol name
            body = pages.get(urlsplit(self.path).path)
            self.send_response(200 if body else 404)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write((body or "").encode())

        def do_POST(self):  # noqa: N802 - BaseHTTPRequestHandler protocol name
            fields = parse_qs(self.rfile.read(int(self.headers.get("Content-Length", "0"))).decode())
            posts.append((self.headers.get("Host", ""), self.path, fields))
            self.send_response(303)
            self.send_header("Location", "/done.html")
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *_args):
            pass

    servers = [ThreadingHTTPServer(("127.0.0.1", 0), Handler) for _ in range(2)]
    for server in servers:
        Thread(target=server.serve_forever, daemon=True).start()
    port, same_port = (server.server_port for server in servers)
    top, cross, same = f"http://127.0.0.1:{port}", f"http://localhost:{port}", f"http://127.0.0.1:{same_port}"
    pages.update({
        "/login.html": LOGIN, "/welcome.html": WELCOME, "/blank.html": BLANK, "/done.html": DONE,
        "/cross.html": _embed(f"{cross}/login.html"), "/same.html": _embed(f"{same}/login.html"),
        "/hidden-cross.html": _embed(f"{cross}/login.html", "width:0;height:0"),
        "/hidden-same.html": _embed(f"{same}/login.html", "width:0;height:0"),
        # A username-first sign-in: the frame asks only for the account, the password comes on its next page.
        "/user.html": USER_FIRST, "/user-cross.html": _embed(f"{cross}/user.html"),
        # The sign-in form on the page itself, beside a frame from another site with no password field.
        "/top.html": LOGIN.replace("</form>", f'</form><iframe src="{cross}/blank.html"></iframe>'),
    })
    try:
        yield SimpleNamespace(top=top, cross=cross, same=same, posts=posts)
    finally:
        for server in servers:
            server.shutdown()


@pytest.fixture
def sites(monkeypatch):
    with _sites() as found:
        admitted = (found.top, found.cross, found.same)
        real = page.https_url

        def https_url(url):
            for origin in admitted:
                if isinstance(url, str) and url.startswith(origin):
                    return url.replace("http://", "https://", 1)
            return real(url)

        monkeypatch.setattr(page, "https_url", https_url)
        monkeypatch.setattr(capture, "_secure_site", lambda site: site in admitted)
        yield found


def _https(origin: str) -> str:
    return origin.replace("http://", "https://", 1)


async def _frame_eval(endpoint: str, origin: str, expression: str):
    """Evaluate in the frame showing `origin`: through the page's own session when it runs in the page's process,
    else through the frame's own target (a cross-site frame's renderer)."""
    async with browser_cdp.CdpClient(endpoint) as cdp:
        for frame, _top in page.frames(await cdp.call("Page.getFrameTree")):
            if str(frame.get("url", "")).startswith(origin):
                try:
                    return await _eval_in(cdp, frame["id"], expression)
                except BrowserSessionError:
                    break
    port = urlsplit(endpoint).port
    with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/list", timeout=2) as response:  # nosec B310 - loopback
        targets = [t for t in json.load(response) if t.get("type") == "iframe" and t.get("url", "").startswith(origin)]
    assert targets, f"no frame of {origin}"
    async with browser_cdp.CdpClient(targets[0]["webSocketDebuggerUrl"]) as cdp:
        tree = await cdp.call("Page.getFrameTree")
        return await _eval_in(cdp, tree["frameTree"]["frame"]["id"], expression)


async def _eval_in(cdp, frame_id: str, expression: str):
    world = await cdp.call("Page.createIsolatedWorld", frameId=frame_id, worldName="test-frames")
    result = await cdp.call("Runtime.evaluate", expression=expression, contextId=world["executionContextId"],
                            returnByValue=True)
    return result["result"].get("value")


async def _ready(endpoint: str, origin: str) -> bool | None:
    try:
        return True if await _frame_eval(endpoint, origin, "document.readyState === 'complete' && !!document.getElementById('user')") else None
    except (AssertionError, OSError, KeyError):
        return None


async def _typed_by_person(endpoint: str, origin: str) -> None:
    await _until(lambda: _ready(endpoint, origin))
    await _frame_eval(endpoint, origin, f"user.value = {json.dumps(ACCOUNT)}; pw.value = {json.dumps(MARKER)}; true")


async def _probe(endpoint: str) -> browser_cdp.PasswordProbe | None:
    probe = await browser_cdp.page_password_probe(endpoint, {})
    return probe if probe.visible_nodes else None


async def _landed(endpoint: str, path: str) -> bool | None:
    async with browser_cdp.CdpClient(endpoint) as cdp:
        url = (await cdp.call("Page.getFrameTree"))["frameTree"]["frame"].get("url", "")
    return True if urlsplit(url).path == path else None


@pytest.fixture
def fresh_capture():
    capture._reset_for_tests()
    browser_steps.open_steps.pop(THREAD, None)
    yield
    browser_steps.open_steps.pop(THREAD, None)
    capture._reset_for_tests()


# Capture: the login the person typed is read from the frame that holds the password field, under its origin.

@pytest.mark.asyncio
@pytest.mark.parametrize("shape", ["cross", "same"])
async def test_a_login_typed_in_a_frame_is_read_under_the_frames_own_origin(sites, fresh_capture, shape, caplog):
    caplog.set_level(logging.DEBUG)
    origin = getattr(sites, shape)
    with _chrome(f"{sites.top}/{shape}.html") as endpoint:
        await _typed_by_person(endpoint, origin)
        probe = await _until(lambda: _probe(endpoint))
        read = await capture._submit(THREAD, endpoint, SimpleNamespace(nodes=probe.visible_nodes))
    assert read == (origin, ACCOUNT, MARKER)
    assert MARKER not in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize("shape", ["cross", "same"])
async def test_the_offer_survives_the_sign_in_landing_on_the_page_that_embedded_the_frame(
        sites, fresh_capture, monkeypatch, shape, caplog):
    caplog.set_level(logging.DEBUG)
    holder = Holder(monkeypatch)
    origin = getattr(sites, shape)
    with _chrome(f"{sites.top}/{shape}.html") as endpoint:
        await _typed_by_person(endpoint, origin)
        probe = await _until(lambda: _probe(endpoint))
        step = browser_steps.PasswordStep(probe.visit, probe.host, endpoint, session="session-1",
                                          nodes=probe.visible_nodes)
        browser_steps.open_steps[THREAD] = step
        await capture.person_submit(THREAD, KEY, endpoint)
        while capture._tasks:
            await asyncio.gather(*list(capture._tasks))
            await asyncio.sleep(0)  # allow task-removal callbacks to run
        assert holder.calls == [("offer_login", KEY, origin, ACCOUNT, MARKER)]
        await _frame_eval(endpoint, origin, "go.click(); true")
        await _until(lambda: _landed(endpoint, "/welcome.html"))
        landed = await browser_cdp.page_password_probe(endpoint, {})
        assert urlsplit(sites.top).hostname == landed.host and not landed.visible_nodes
        capture.step_decided(THREAD, landed, "settle", None)
    assert holder.calls[1:] == [("confirm_offer", KEY)]
    assert [(host, fields) for host, _, fields in sites.posts] == [(urlsplit(origin).netloc, {"user": [ACCOUNT], "pw": [MARKER]})]
    assert MARKER not in caplog.text and MARKER not in repr(vars(step)) and MARKER not in repr(capture._threads)


# Fill: only the frame whose origin is the saved site's is typed into, and its form is sent by its own button.

@pytest.mark.asyncio
@pytest.mark.parametrize("shape", ["cross", "same"])
async def test_a_saved_login_is_typed_into_the_matching_frame_and_sent_by_its_button(sites, shape, caplog):
    caplog.set_level(logging.DEBUG)
    origin = getattr(sites, shape)
    with _chrome(f"{sites.top}/{shape}.html") as endpoint:
        await _until(lambda: _ready(endpoint, origin))
        # The field's own declaration is read: the same form asking for a new password says so.
        await _frame_eval(endpoint, origin, "pw.setAttribute('autocomplete', 'section-join New-Password')")
        async with browser_cdp.CdpClient(endpoint) as cdp:
            joining = await page.find_form(cdp, _https(origin), saved_logins.normalized_site)
            assert isinstance(joining, page.SignInForm) and joining.new_password is True
        await _frame_eval(endpoint, origin, "pw.setAttribute('autocomplete', 'current-password')")
        async with browser_cdp.CdpClient(endpoint) as cdp:
            form = await page.find_form(cdp, _https(origin), saved_logins.normalized_site)
            assert isinstance(form, page.SignInForm), form
            assert form.top is False and form.new_password is False
            assert await page.type_values(cdp, form, ACCOUNT, MARKER) == "typed"
            assert await _frame_eval(endpoint, origin, "[user.value, pw.value]") == [ACCOUNT, MARKER]
            assert await page.submit(cdp, form) == "clicked"
        await _until(lambda: _landed(endpoint, "/welcome.html"))
    assert sites.posts == [(urlsplit(origin).netloc, "/login", {"user": [ACCOUNT], "pw": [MARKER]})]
    assert MARKER not in caplog.text and MARKER not in repr(form)


@pytest.mark.asyncio
@pytest.mark.parametrize(("shape", "saved"), [
    # The page's origin is the saved site's, but the password field's frame isn't.
    ("cross", "top"), ("same", "top"),
    # A frame of the saved site is on the page, but the password field is in the page itself.
    ("top", "cross"),
    # The saved site is the other frame origin.
    ("cross", "same"), ("same", "cross"),
])
async def test_a_field_whose_frame_isnt_the_saved_origin_is_refused_and_left_empty(sites, shape, saved):
    origin = sites.top if shape == "top" else getattr(sites, shape)
    with _chrome(f"{sites.top}/{shape}.html") as endpoint:
        if shape == "top":
            await _until(lambda: _probe(endpoint))
        else:
            await _until(lambda: _ready(endpoint, origin))
        async with browser_cdp.CdpClient(endpoint) as cdp:
            assert await page.find_form(cdp, _https(getattr(sites, saved)), saved_logins.normalized_site) == "frame_origin"
        if shape != "top":
            assert await _frame_eval(endpoint, origin, "[user.value, pw.value]") == ["", ""]


@pytest.mark.asyncio
@pytest.mark.parametrize("shape", ["hidden-cross", "hidden-same"])
async def test_a_field_in_a_frame_that_doesnt_show_is_not_filled(sites, shape):
    origin = sites.cross if shape == "hidden-cross" else sites.same
    with _chrome(f"{sites.top}/{shape}.html") as endpoint:
        await _until(lambda: _ready(endpoint, origin))
        async with browser_cdp.CdpClient(endpoint) as cdp:
            assert await page.find_form(cdp, _https(origin), saved_logins.normalized_site) == "hidden_frame"


@pytest.mark.asyncio
@pytest.mark.parametrize("shape", ["cross", "same", "top", "user-cross"])
async def test_the_usernames_list_follows_the_sign_in_fields_frame(sites, shape):
    """A field in a frame lists its frame's site, never the page's; one in the page itself lists by the page."""
    expected = {"cross": _https(sites.cross), "same": _https(sites.same), "top": page.PAGE_ADDRESS,
                "user-cross": _https(sites.cross)}[shape]
    with _chrome(f"{sites.top}/{shape}.html") as endpoint:
        if shape == "top":
            await _until(lambda: _probe(endpoint))
        else:
            await _until(lambda: _ready(endpoint, sites.same if shape == "same" else sites.cross))
        async with browser_cdp.CdpClient(endpoint) as cdp:
            assert await page.listing_origin(cdp) == expected


@pytest.mark.asyncio
async def test_the_sign_in_request_a_cross_site_frame_sends_is_seen(sites):
    """The fill's result reads the sign-in POST; one sent from a cross-site frame's own process counts too."""
    with _chrome(f"{sites.top}/cross.html") as endpoint:
        await _until(lambda: _ready(endpoint, sites.cross))
        tracker = page.Requests("localhost")
        await tracker.start(endpoint)
        try:
            tracker.submitted(asyncio.get_running_loop().time() - 1)
            await _frame_eval(endpoint, sites.cross, "go.click(); true")
            deadline = time.monotonic() + 10
            while not tracker.seen and time.monotonic() < deadline:
                await asyncio.sleep(0.05)
        finally:
            await tracker.stop()
    assert tracker.seen >= 1
