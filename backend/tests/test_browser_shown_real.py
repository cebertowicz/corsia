"""The shown test (browser_shown) on real Chrome: a field the person can't see is never shown, one they can is.

Also: a sign-in page stays restricted for the agent when Chrome shows the same document again.

Runs only when CORSIA_TEST_CHROME names a Chrome or Chromium binary, like test_browser_frame_password_real.
"""
import asyncio
import os
import time
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

import pytest

from host_access import browser_cdp, browser_control, browser_pane, browser_shown, browser_step_lifecycle
from host_access.browser_session_state import BrowserSessionError
from tests.test_browser_frame_password_real import _chrome
from tests.test_browser_person_step import THREAD, plan  # noqa: F401 - plan is a fixture

CHROME = os.environ.get("CORSIA_TEST_CHROME", "")
pytestmark = pytest.mark.skipif(not (CHROME and os.access(CHROME, os.X_OK)), reason="set CORSIA_TEST_CHROME to a Chrome binary")

_FIELD = '<input id="{id}" type="password" style="width:120px; height:24px{style}">'
# Each case: its markup around one password field, and whether the person can see that field.
CASES = {
    "plain": ('<div>{field}</div>', "", True),
    # The sign-in shape that opened this: the field laid out, inside a wrapper 0 px high that hides its overflow.
    "zero_high_wrapper": ('<div style="height:0; overflow:hidden">{field}</div>', "", False),
    "scrolled_container": ('<div style="height:40px; overflow:auto"><div style="height:300px"></div>{field}</div>', "", True),
    "opacity_ancestor": ('<div style="opacity:0"><div>{field}</div></div>', "", False),
    "visibility_hidden": ('<div>{field}</div>', "; visibility:hidden", False),
    "display_none": ('<div>{field}</div>', "; display:none", False),
    "floating_label": ('<div style="position:relative"><label style="position:absolute; left:0; top:0; width:120px;'
                       ' height:24px; background:white">Password</label>{field}</div>', "", True),
    "clip_path_wrapper": ('<div style="clip-path:inset(50%)">{field}</div>', "", False),
    "absolute_escapes_static_clip": ('<div style="height:0; overflow:hidden">{field}</div>',
                                     "; position:absolute; left:10px; top:600px", True),
    # Overflow and clip-path need a box to clip: an inline label has no block box, a contents wrapper none at all.
    "inline_label_overflow": ('<label style="overflow:hidden">{field}</label>', "", True),
    "contents_wrapper_overflow": ('<span style="display:contents; overflow:hidden">{field}</span>', "", True),
    "contents_wrapper_clip_path": ('<div style="display:contents; clip-path:inset(50%)">{field}</div>', "", True),
}


# Show password puts a new text input, holding what was typed, in the password field's place.
SIGN_IN = """<!doctype html><title>Sign in</title><input id="pw" type="password"><input id="show" type="checkbox">
<script>show.addEventListener('change', () => {
  const plain = document.createElement('input');
  plain.id = 'plain';
  plain.value = pw.value;
  pw.replaceWith(plain);
});</script>"""
NEXT = "<!doctype html><title>Next</title><p>Signed in</p>"


def _page() -> str:
    parts = []
    for name, (markup, style, _shown) in CASES.items():
        parts.append(f'<section style="margin:8px">{markup.format(field=_FIELD.format(id=name, style=style))}</section>')
    shadow = ("<div id=host></div><script>const root = document.getElementById('host').attachShadow({mode: 'closed'});"
              "root.innerHTML = '<div style=\"height:0; overflow:hidden\"><input type=password id=shadowed></div>';"
              "</script>")
    return "<html><body style='margin:0'>" + "".join(parts) + shadow + "</body></html>"


@contextmanager
def _site(path: str = "/page.html"):
    pages = {"/page.html": _page(), "/sign-in.html": SIGN_IN, "/next.html": NEXT}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802 - BaseHTTPRequestHandler protocol name
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(pages.get(self.path, "").encode())

        def log_message(self, *_args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_port}{path}"
    finally:
        server.shutdown()


async def _backend_node(cdp: browser_cdp.CdpClient, element: str) -> int:
    deadline = time.monotonic() + 15
    while True:
        root = (await cdp.call("DOM.getDocument", depth=-1, pierce=True))["root"]
        found = _find(root, element)
        if found is not None:
            return found
        if time.monotonic() > deadline:
            raise AssertionError(f"{element} did not load")
        await asyncio.sleep(0.2)


def _find(node: dict, element: str) -> int | None:
    attributes = node.get("attributes") or []
    if "id" in attributes[::2] and attributes[attributes[::2].index("id") * 2 + 1] == element:
        return node["backendNodeId"]
    for child in (node.get("children") or []) + (node.get("shadowRoots") or []):
        if (found := _find(child, element)) is not None:
            return found
    return None


@pytest.mark.asyncio
async def test_shown_counts_each_ancestor_clip_and_never_a_label_over_the_field():
    with _site() as url, _chrome(url) as endpoint:
        async with browser_cdp.CdpClient(endpoint) as cdp:
            shows = browser_shown.Shown()
            answers = {name: await shows(cdp, await _backend_node(cdp, name)) for name in CASES}
            shadowed = await shows(cdp, await _backend_node(cdp, "shadowed"))
    assert answers == {name: shown for name, (_markup, _style, shown) in CASES.items()}
    assert shadowed is False


@pytest.mark.asyncio
async def test_the_probe_reports_a_field_in_a_zero_high_wrapper_as_visible_but_not_shown():
    """The read guard still covers the clipped field (visible); the password step and the fill don't (shown)."""
    with _site() as url, _chrome(url) as endpoint:
        async with browser_cdp.CdpClient(endpoint) as cdp:
            clipped = await _backend_node(cdp, "zero_high_wrapper")
            plain = await _backend_node(cdp, "plain")
        probe = await browser_cdp.page_password_probe(endpoint, {})
    assert {clipped, plain} <= probe.visible_nodes
    assert plain in probe.shown_nodes and clipped not in probe.shown_nodes
    assert probe.shown_nodes <= probe.visible_nodes


async def _value(endpoint: str, expression: str) -> object:
    async with browser_cdp.CdpClient(endpoint) as cdp:
        answer = await cdp.call("Runtime.evaluate", expression=expression, returnByValue=True)
    return answer["result"].get("value")


async def _until_true(endpoint: str, expression: str) -> None:
    deadline = time.monotonic() + 15
    while await _value(endpoint, expression) is not True:
        assert time.monotonic() < deadline, f"never true: {expression}"
        await asyncio.sleep(0.05)


async def _person_types_q(endpoint: str) -> None:
    """One key press in the pane, sent to the page as the stream sends it."""
    for kind in ("keyDown", "keyUp"):
        event = {"eventType": kind, "key": "q", "code": "KeyQ", "keyCode": 81,
                 "text": "q" if kind == "keyDown" else "", "modifiers": 0}
        await browser_pane.before_person_input(THREAD, "input_keyboard", event, "pane")
        await browser_cdp.dispatch_key_event(endpoint, event)
        browser_control.person_input(THREAD)


@pytest.mark.asyncio
async def test_a_sign_in_page_shown_again_stays_restricted_after_its_field_is_swapped(plan, monkeypatch):  # noqa: F811
    """The restriction belongs to the document, so it holds after the person moves on and returns, with the password
    field swapped for a text field by the page's own Show password box."""
    with _site("/sign-in.html") as url, _chrome(url) as endpoint:
        async def probe(known):
            return await browser_cdp.page_password_probe(endpoint, known)

        async def page_endpoint(*_args):
            return endpoint

        async def agent(*command):
            return await browser_control.check_page_access(THREAD, probe, command, session="session-one")

        monkeypatch.setattr(browser_pane, "session_identity", lambda _thread: "session-one")
        monkeypatch.setattr(browser_pane, "_page_endpoint", page_endpoint)
        # Only the agent's own check sees the page move on; a timed check could fall in the middle of the move.
        monkeypatch.setattr(browser_step_lifecycle, "REPROBE_EVERY", 60)
        monkeypatch.setattr(browser_step_lifecycle, "REPROBE_AFTER_INPUT", 60)
        browser_control.pane_connected(THREAD, "pane", None, probe, session=lambda: "session-one")
        await _until_true(endpoint, "document.readyState === 'complete' && !!window.show")
        with pytest.raises(BrowserSessionError, match="asks for a password"):
            await agent("snapshot")
        await _value(endpoint, "window.kept = true; pw.focus()")
        await _person_types_q(endpoint)
        await _until_true(endpoint, "pw.value === 'q'")

        # The page moves on: the next page is the agent's, screenshots included.
        await _value(endpoint, "location.href = '/next.html'")
        await _until_true(endpoint, "document.title === 'Next' && document.readyState === 'complete'")
        assert not (await agent("snapshot")).filled_field_visit
        await agent("screenshot", "shot.png")

        await _value(endpoint, "history.back()")
        await _until_true(endpoint, "document.title === 'Sign in' && window.kept === true")
        await _value(endpoint, "show.click()")
        await _until_true(endpoint, "!!window.plain && plain.value === 'q' && !document.getElementById('pw')")
        assert (await agent("snapshot")).filled_field_visit
        with pytest.raises(BrowserSessionError, match="until you open another page or reload"):
            await agent("screenshot", "shot.png")
