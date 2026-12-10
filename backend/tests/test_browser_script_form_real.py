"""A sign-in whose forms declare no method and are sent by the page's own script, on real Chrome.

The shape is a two-step sign-in in a single-page app: an email form, then a password form, neither with a method or
an action attribute; each submit is caught by the page's script, and the password goes out in a script POST. The
method getter answers 'get' for such a form, so the saved-login fill and the saved-item fill once refused it as a
form that would put the password in the page address. A form that declares GET, on the form or on its submit button,
is still refused. A form that declares no method and that no script catches is sent by the browser by GET; after a
fill, its first such send is stopped and the field emptied, so the value reaches no address.

Runs only when CORSIA_TEST_CHROME names a Chrome or Chromium binary (as test_browser_item_fill_real.py). The fixture
site is plain http on 127.0.0.1, so each test admits that one origin through the fill's https check. CI runs this file
in browser-native.yml.
"""
from __future__ import annotations

import asyncio
import json
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

import pytest

from host_access import browser_cdp, browser_login_page as page
from tests.test_browser_frame_password_real import CHROME, _chrome, _until

pytestmark = [pytest.mark.integration, pytest.mark.skipif(not CHROME, reason="set CORSIA_TEST_CHROME to a Chrome binary")]

ACCOUNT = "person@example.com"
VALUE = "zq-script-form-7d41c2a9"
TWO_STEP = """<!doctype html><title>Sign in</title>
<form id=first><input id=user type=email autocomplete=username><button id=next>Next</button></form>
<form id=second hidden><input id=pw type=password autocomplete=current-password><button id=go>Sign in</button></form>
<script>window.ready = true;
first.addEventListener('submit', e => { e.preventDefault(); first.hidden = true; second.hidden = false; });
second.addEventListener('submit', e => { e.preventDefault();
  fetch('/signin', {method: 'POST', body: new URLSearchParams({user: user.value, pw: pw.value})})
    .then(() => { document.title = 'Sent'; }); });
</script>"""
# Each declares GET in a way the browser honors when the form is sent.
DECLARED_GET = {
    "form": "<form method=get><input id=pw type=password><button>Sign in</button></form>",
    "upper": "<form method=GET action=/find><input id=pw type=password><button>Sign in</button></form>",
    "button": "<form method=post><input id=pw type=password><button formmethod=get>Sign in</button></form>",
    "empty": "<form method=\"\"><input id=pw type=password><button>Sign in</button></form>",
    "unknown": "<form method=post><input id=pw type=password><button formmethod=fetch>Sign in</button></form>",
}
# No method and no script: the browser itself sends it, by GET.
UNCAUGHT = "<form action=/after><input id=pw type=password><button id=go>Sign in</button></form>"


@contextmanager
def _site():
    requests: list[tuple[str, str, str]] = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802 - BaseHTTPRequestHandler protocol name
            requests.append(("GET", self.path, ""))
            name = self.path.lstrip("/").split(".")[0]
            body = TWO_STEP if name == "two-step" else "<!doctype html><title>Get</title>" + (
                UNCAUGHT if name == "uncaught" else DECLARED_GET.get(name, ""))
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write((body + "<script>window.ready = true;</script>").encode())

        def do_POST(self):  # noqa: N802 - BaseHTTPRequestHandler protocol name
            length = int(self.headers.get("Content-Length") or 0)
            requests.append(("POST", self.path, self.rfile.read(length).decode()))
            self.send_response(204)
            self.end_headers()

        def log_message(self, *_args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_port}", requests
    finally:
        server.shutdown()


@pytest.fixture
def site(monkeypatch):
    monkeypatch.setattr(page, "https_url", lambda url: url if isinstance(url, str) and url.startswith("http") else None)
    with _site() as found:
        yield found


async def _read(cdp, expression: str):
    return (await cdp.call("Runtime.evaluate", expression=expression, returnByValue=True))["result"]["value"]


async def _ready(cdp) -> bool | None:
    return True if await _read(cdp, "document.readyState === 'complete' && window.ready === true") else None


async def _node(cdp, element: str) -> int:
    document = await cdp.call("DOM.getDocument", depth=0)
    found = await cdp.call("DOM.querySelector", nodeId=document["root"]["nodeId"], selector=f"#{element}")
    return (await cdp.call("DOM.describeNode", nodeId=found["nodeId"]))["node"]["backendNodeId"]


def _normalize(url: str) -> str:
    return url.rstrip("/")


@pytest.mark.asyncio
async def test_a_script_sent_two_step_sign_in_is_filled_and_the_password_never_reaches_an_address(site):
    origin, requests = site
    with _chrome(f"{origin}/two-step.html") as endpoint:
        async with browser_cdp.CdpClient(endpoint) as cdp:
            await _until(lambda: _ready(cdp))
            assert await page.find_form(cdp, origin, _normalize) == "no_field"
            await _read(cdp, f"user.value = {json.dumps(ACCOUNT)}; next.click(); true")
            await _until(lambda: _read(cdp, "second.hidden ? null : true"))
            form = await page.find_form(cdp, origin, _normalize)
            assert isinstance(form, page.SignInForm), form
            assert await page.type_values(cdp, form, None, VALUE) == "typed"
            assert await page.submit(cdp, form) in {"enter", "clicked"}
            await _until(lambda: _read(cdp, "document.title === 'Sent' ? true : null"))
            assert VALUE not in await _read(cdp, "location.href")
    assert [path for method, path, _ in requests if method == "POST"] == ["/signin"]
    assert VALUE in next(body for method, _, body in requests if method == "POST")
    assert not any(VALUE in path for _, path, _ in requests)


@pytest.mark.asyncio
async def test_a_saved_item_is_filled_into_a_form_that_declares_no_method(site):
    origin, _ = site
    with _chrome(f"{origin}/two-step.html") as endpoint:
        async with browser_cdp.CdpClient(endpoint) as cdp:
            await _until(lambda: _ready(cdp))
            await _read(cdp, "first.hidden = true; second.hidden = false; true")
            field = await page.item_field(cdp, None, await _node(cdp, "pw"), origin, _normalize)
            assert isinstance(field, page.ItemField), field
            assert await page.fill_item(cdp, field, VALUE) == "typed"
            assert await _read(cdp, "pw.value") == VALUE


async def _no_address_got(cdp, requests, origin: str) -> None:
    """After a stopped send: no navigation began, the field is empty, and no request's address carries the value."""
    await asyncio.sleep(1)
    assert await _read(cdp, "location.href") == f"{origin}/uncaught.html"
    assert await _read(cdp, "pw.value") == ""
    assert not any(path.startswith("/after") or VALUE in path for _, path, _ in requests), requests


@pytest.mark.asyncio
async def test_a_saved_login_typed_into_a_form_no_script_catches_is_never_sent_by_get(site):
    origin, requests = site
    with _chrome(f"{origin}/uncaught.html") as endpoint:
        async with browser_cdp.CdpClient(endpoint) as cdp:
            await _until(lambda: _ready(cdp))
            form = await page.find_form(cdp, origin, _normalize)
            assert isinstance(form, page.SignInForm), form
            assert await page.type_values(cdp, form, None, VALUE) == "typed"
            assert await page.submit(cdp, form) == "blocked"
            await _no_address_got(cdp, requests, origin)


@pytest.mark.asyncio
async def test_a_saved_item_in_a_form_no_script_catches_is_never_sent_by_get_on_the_next_click(site):
    origin, requests = site
    with _chrome(f"{origin}/uncaught.html") as endpoint:
        async with browser_cdp.CdpClient(endpoint) as cdp:
            await _until(lambda: _ready(cdp))
            field = await page.item_field(cdp, None, await _node(cdp, "pw"), origin, _normalize)
            assert isinstance(field, page.ItemField), field
            assert await page.fill_item(cdp, field, VALUE) == "typed"
            await _read(cdp, "go.click(); true")
            await _no_address_got(cdp, requests, origin)


@pytest.mark.asyncio
async def test_a_saved_login_after_a_saved_item_in_the_same_form_still_finds_its_send_stopped(site):
    # A second fill's guard on the same form once read the first guard's stop as the page's script taking the send.
    origin, requests = site
    with _chrome(f"{origin}/uncaught.html") as endpoint:
        async with browser_cdp.CdpClient(endpoint) as cdp:
            await _until(lambda: _ready(cdp))
            field = await page.item_field(cdp, None, await _node(cdp, "pw"), origin, _normalize)
            assert isinstance(field, page.ItemField), field
            assert await page.fill_item(cdp, field, VALUE) == "typed"
            form = await page.find_form(cdp, origin, _normalize)
            assert isinstance(form, page.SignInForm), form
            assert await page.type_values(cdp, form, None, VALUE) == "typed"
            assert await page.submit(cdp, form) == "blocked"
            await _no_address_got(cdp, requests, origin)


@pytest.mark.asyncio
@pytest.mark.parametrize("shape", sorted(DECLARED_GET))
async def test_a_form_that_declares_get_is_still_refused_and_left_empty(site, shape):
    origin, _ = site
    with _chrome(f"{origin}/{shape}.html") as endpoint:
        async with browser_cdp.CdpClient(endpoint) as cdp:
            await _until(lambda: _ready(cdp))
            assert await page.find_form(cdp, origin, _normalize) == "get_form"
            assert await page.item_field(cdp, None, await _node(cdp, "pw"), origin, _normalize) == "get_form"
            assert await _read(cdp, "pw.value") == ""
