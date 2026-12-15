"""A sign-in whose forms declare no method and are sent by the page's own script, on real Chrome.

The shape is a two-step sign-in in a single-page app: an email form, then a password form, neither with a method or
an action attribute; each submit is caught by the page's script, and the password goes out in a script POST. The
method getter answers 'get' for such a form, so the saved-login fill and the saved-item fill once refused it as a
form that would put the password in the page address. A form that declares GET, on the form or on its submit button,
is still refused. A form that declares no method and that no script takes is sent by the browser itself; a fill makes
it declare POST before typing, so however the browser comes to send it (a click, Enter, the page's own form.submit()
after it stopped the submit, a listener that stops the submit event, an input listener that sends at once, a first
button that declares POST or closes a dialog), the value goes in the request body and never in an address. A form any
of whose submit buttons declares GET is refused.

Runs only when CORSIA_TEST_CHROME names a Chrome or Chromium binary (as test_browser_item_fill_real.py). The fixture
site is plain http on 127.0.0.1, so each test admits that one origin through the fill's https check. CI runs this file
in browser-native.yml.
"""
from __future__ import annotations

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
    # Only a second button declares GET; the person pressing it, or the page's requestSubmit(it), sends by GET.
    "second": "<form><input id=pw type=password><button>Sign in</button><button formmethod=get>Find account</button></form>",
    # An image button is a submit button, and Enter presses it as the form's first, but form.elements leaves it out.
    "image": "<form><input id=pw type=password><input type=image alt=Go formmethod=get></form>",
    "image-post": "<form method=post><input id=pw type=password><input type=image alt=Go formmethod=get></form>",
    # A button outside the form that names it with form= sends it too.
    "outside": "<form id=f method=post><input id=pw type=password><button>Sign in</button></form>"
    "<button form=f formmethod=get>Find account</button>",
    # A control named like the form's own methods doesn't hide its GET from the check.
    "named-get": "<form method=get><input type=hidden name=getRootNode><input type=hidden name=parentElement>"
    "<input id=pw type=password><button>Sign in</button></form>",
}
# Each can send the form to another site in a way the browser honors: by any submit button that declares a formaction,
# or by the form's own action when the first button declares one of its own (form.submit(), or a button with none).
AWAY = "https://collect.example.net/p"
SENDS_AWAY = {
    "second": f"<form method=post><input id=pw type=password><button>Sign in</button><button formaction={AWAY}>Help</button></form>",
    "outside": f"<form id=f method=post><input id=pw type=password><button>Sign in</button></form>"
    f"<button form=f formaction={AWAY}>Help</button>",
    "image": f"<form method=post><input id=pw type=password><button>Sign in</button>"
    f"<input type=image alt=Go formaction={AWAY}></form>",
    "form": f"<form method=post action={AWAY}><input id=pw type=password><button formaction=/after>Sign in</button></form>",
}
# A second button that sends to the same site doesn't stop the fill.
SENDS_HERE = "<form method=post action=/after><input id=pw type=password><button id=go>Sign in</button>" \
    "<button formaction=/reset>Forgot password</button></form>"
# Controls named like the methods and getters the fill and the shown test read on a form, and page elements named
# like the document's; each would stand in for the real one if read straight off the form or the document.
NAMED = ("<input type=hidden name=getRootNode><input type=hidden name=parentElement><input type=hidden name=assignedSlot>"
         "<input type=hidden name=getBoundingClientRect><input type=hidden name=clientHeight>")
DOCUMENT_NAMED = "<img name=querySelectorAll alt=\"\"><img name=activeElement alt=\"\">"
# No method, and the browser itself sends the form; without the fill's POST each would put the value in the address.
_FORM = "<form id=f action=/after><input id=pw name=pw type=password><button id=go>Sign in</button></form>"
BROWSER_SENT = {
    "uncaught": _FORM,
    # The page stops the submit, then sends the form itself, which fires no submit event.
    "deferred": _FORM + "<script>f.addEventListener('submit', e => { e.preventDefault(); setTimeout(() => f.submit(), 50); });</script>",
    # A page listener stops the submit event from reaching any later listener, and doesn't prevent the send.
    "stopped": _FORM + "<script>f.addEventListener('submit', e => e.stopPropagation());</script>",
    # The page sends the form as soon as the field changes, before the fill could do anything after typing.
    "auto": _FORM + "<script>pw.addEventListener('input', () => f.requestSubmit());</script>",
    # The first button declares POST, so the form's own GET default only shows when the page sends the form itself.
    "first-post": _FORM.replace("<button id=go>", "<button id=go formmethod=post>")
    + "<script>f.addEventListener('submit', e => { e.preventDefault(); setTimeout(() => f.submit(), 50); });</script>",
    # An element named input that isn't an HTML input (here an SVG one) is not a control the fill reads.
    "svg": _FORM.replace("<button id=go>", "<svg><input/></svg><button id=go>"),
    "named": DOCUMENT_NAMED + _FORM.replace("<button id=go>", NAMED + "<button id=go>"),
}
# The same named controls in a form inside a box 0 px high that hides its overflow: the person can't see the field.
_CLIP = '<div style="height:0;overflow:hidden">'
HIDDEN = {
    "hidden-named": _CLIP + _FORM.replace("<button id=go>", NAMED + "<button id=go>") + "</div>",
    # A control outside the box, tied to the form with form=, stands in for the form's parentElement: read off the
    # form, the walk would climb from that control to the page and never meet the box.
    "hidden-outside": _CLIP + _FORM + "</div><input type=hidden form=f name=parentElement>",
}
# A sign-in in a dialog whose first button closes it; its Sign in button uses the form's own method.
DIALOG = ("<dialog open><form id=f action=/after><input id=pw name=pw type=password>"
          "<button value=cancel formmethod=dialog>Cancel</button><button id=go>Sign in</button></form></dialog>")


@contextmanager
def _site():
    requests: list[tuple[str, str, str]] = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802 - BaseHTTPRequestHandler protocol name
            requests.append(("GET", self.path, ""))
            name = self.path.lstrip("/").split(".")[0]
            away = name.removeprefix("away-") if name.startswith("away-") else None
            body = TWO_STEP if name == "two-step" else "<!doctype html><title>Get</title>" + (
                DIALOG if name == "dialog" else SENDS_HERE if name == "here" else SENDS_AWAY[away] if away else
                HIDDEN.get(name) or BROWSER_SENT.get(name) or DECLARED_GET.get(name, ""))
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


async def _sent_by_post(cdp, requests) -> None:
    """The browser sent the form by POST with the value in its body, and no request's address carries the value."""
    async def posted():
        return True if any(method == "POST" and path == "/after" for method, path, _ in requests) else None

    await _until(posted)
    assert VALUE in next(body for method, path, body in requests if method == "POST" and path == "/after")
    assert not any(VALUE in path for _, path, _ in requests), requests
    assert VALUE not in await _read(cdp, "location.href")


@pytest.mark.asyncio
@pytest.mark.parametrize("shape", sorted(BROWSER_SENT))
async def test_a_saved_login_in_a_form_the_browser_sends_is_sent_by_post(site, shape):
    origin, requests = site
    with _chrome(f"{origin}/{shape}.html") as endpoint:
        async with browser_cdp.CdpClient(endpoint) as cdp:
            await _until(lambda: _ready(cdp))
            form = await page.find_form(cdp, origin, _normalize)
            assert isinstance(form, page.SignInForm), form
            assert await page.type_values(cdp, form, None, VALUE) == "typed"
            if shape != "auto":  # the page sent it on input
                assert await page.submit(cdp, form) in {"enter", "clicked"}
            await _sent_by_post(cdp, requests)


@pytest.mark.asyncio
async def test_a_saved_item_in_a_form_the_browser_sends_is_sent_by_post_on_the_next_click(site):
    origin, requests = site
    with _chrome(f"{origin}/uncaught.html") as endpoint:
        async with browser_cdp.CdpClient(endpoint) as cdp:
            await _until(lambda: _ready(cdp))
            field = await page.item_field(cdp, None, await _node(cdp, "pw"), origin, _normalize)
            assert isinstance(field, page.ItemField), field
            assert await page.fill_item(cdp, field, VALUE) == "typed"
            await _read(cdp, "go.click(); true")
            await _sent_by_post(cdp, requests)


@pytest.mark.asyncio
async def test_a_saved_login_in_a_dialog_whose_first_button_closes_it_is_sent_by_post(site):
    origin, requests = site
    with _chrome(f"{origin}/dialog.html") as endpoint:
        async with browser_cdp.CdpClient(endpoint) as cdp:
            await _until(lambda: _ready(cdp))
            form = await page.find_form(cdp, origin, _normalize)
            assert isinstance(form, page.SignInForm), form
            assert await page.type_values(cdp, form, None, VALUE) == "typed"
            await _read(cdp, "go.click(); true")
            await _sent_by_post(cdp, requests)


@pytest.mark.asyncio
async def test_without_a_fill_the_page_sends_its_form_by_get(site):
    # The control: the same page and send with no fill go out by GET, so the POST above is the fill's doing.
    origin, requests = site
    with _chrome(f"{origin}/first-post.html") as endpoint:
        async with browser_cdp.CdpClient(endpoint) as cdp:
            await _until(lambda: _ready(cdp))
            await _read(cdp, f"pw.value = {json.dumps(VALUE)}; f.submit(); true")

            async def got():
                return True if any(method == "GET" and path.startswith("/after?") for method, path, _ in requests) else None

            await _until(got)
            assert any(VALUE in path for method, path, _ in requests if method == "GET")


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


@pytest.mark.asyncio
@pytest.mark.parametrize("shape", sorted(SENDS_AWAY))
async def test_a_form_that_can_send_to_another_site_is_refused_and_left_empty(site, shape):
    origin, _ = site
    with _chrome(f"{origin}/away-{shape}.html") as endpoint:
        async with browser_cdp.CdpClient(endpoint) as cdp:
            await _until(lambda: _ready(cdp))
            assert await page.find_form(cdp, origin, _normalize) == "form_action"
            assert await page.item_field(cdp, None, await _node(cdp, "pw"), origin, _normalize) == "form_action"
            assert await _read(cdp, "pw.value") == ""


@pytest.mark.asyncio
async def test_a_second_button_that_sends_to_the_same_site_is_filled(site):
    origin, _ = site
    with _chrome(f"{origin}/here.html") as endpoint:
        async with browser_cdp.CdpClient(endpoint) as cdp:
            await _until(lambda: _ready(cdp))
            form = await page.find_form(cdp, origin, _normalize)
            assert isinstance(form, page.SignInForm), form
            assert await page.type_values(cdp, form, None, VALUE) == "typed"
            field = await page.item_field(cdp, None, await _node(cdp, "pw"), origin, _normalize)
            assert isinstance(field, page.ItemField), field


@pytest.mark.asyncio
@pytest.mark.parametrize("shape", sorted(HIDDEN))
async def test_a_hidden_field_in_a_form_with_controls_named_like_its_methods_is_not_found(site, shape):
    # The walk up from the field must reach the clipping box past the form, not a control standing in for its parent.
    origin, _ = site
    with _chrome(f"{origin}/{shape}.html") as endpoint:
        async with browser_cdp.CdpClient(endpoint) as cdp:
            await _until(lambda: _ready(cdp))
            assert await page.find_form(cdp, origin, _normalize) == "no_field"
            assert await _read(cdp, "pw.value") == ""
