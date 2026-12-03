"""The shown test (browser_shown) on real Chrome: a field the person can't see is never shown, one they can is.

Runs only when CORSIA_TEST_CHROME names a Chrome or Chromium binary, like test_browser_frame_password_real.
"""
import asyncio
import os
import time
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

import pytest

from host_access import browser_cdp, browser_shown
from tests.test_browser_frame_password_real import _chrome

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


def _page() -> str:
    parts = []
    for name, (markup, style, _shown) in CASES.items():
        parts.append(f'<section style="margin:8px">{markup.format(field=_FIELD.format(id=name, style=style))}</section>')
    shadow = ("<div id=host></div><script>const root = document.getElementById('host').attachShadow({mode: 'closed'});"
              "root.innerHTML = '<div style=\"height:0; overflow:hidden\"><input type=password id=shadowed></div>';"
              "</script>")
    return "<html><body style='margin:0'>" + "".join(parts) + shadow + "</body></html>"


@contextmanager
def _site():
    body = _page().encode()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802 - BaseHTTPRequestHandler protocol name
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/page.html"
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
            answers = {name: await browser_shown.shown(cdp, await _backend_node(cdp, name)) for name in CASES}
            shadowed = await browser_shown.shown(cdp, await _backend_node(cdp, "shadowed"))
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
