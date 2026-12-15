"""Real agent-browser proof: with the person's pane open, an agent's click opens a custom dropdown and chooses from it.

A custom dropdown (no <select>) opens its list on mousedown, as many form libraries do, and an option is chosen on
its own mousedown or on click. A third opens on pointerdown and cancels it, toggling on mousedown too, so a press
that also sent mousedown would close it again; its options choose on pointerdown. With the pane open an agent's
click is a page-context write, which used to send only a click event, so no list opened.

CORSIA_BROWSER_E2E=1 ... python -m pytest backend/tests/test_browser_shared_dropdown_e2e.py -m integration
CI runs this file in browser-native.yml.
"""
from __future__ import annotations

import os
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from uuid import uuid4

import pytest

from host_access import browser_control, browser_dom_write, browser_session_commands
from host_access.browser_sessions import BrowserSessionOwner
from tests.test_browser_shared_e2e import cdp_value

DROPDOWN = """<!doctype html><title>Dropdown fixture</title>
<style>.list { display: none } .open .list { display: block } li { padding: 4px }</style>
<label id=label>State</label>
<div id=state class=picker role=combobox aria-labelledby=label aria-expanded=false tabindex=0>
  <span id=shown>Choose one</span>
  <ul class=list role=listbox><li id=ca role=option>California</li><li id=or role=option>Oregon</li></ul>
</div>
<div id=kind class=picker role=combobox aria-expanded=false tabindex=0>
  <span id=kind-shown>Choose a kind</span>
  <ul class=list role=listbox><li id=full role=option>Full time</li><li id=part role=option>Part time</li></ul>
</div>
<div id=pay role=combobox aria-expanded=false tabindex=0>
  <span id=pay-shown>Choose a schedule</span>
  <ul class=list role=listbox><li id=weekly role=option>Weekly</li><li id=monthly role=option>Monthly</li></ul>
</div>
<script>
window.events = [];
for (const picker of document.querySelectorAll('.picker')) {
  // The list opens on the press, the way the person's own click opens it.
  picker.addEventListener('mousedown', event => {
    if (event.target.closest('li')) return;
    events.push(picker.id + ':open');
    picker.classList.toggle('open');
    picker.setAttribute('aria-expanded', picker.classList.contains('open'));
  });
}
// One list chooses on the option's mousedown, the other on its click.
for (const option of document.querySelectorAll('#state li'))
  option.addEventListener('mousedown', () => { shown.textContent = option.textContent; state.classList.remove('open'); });
for (const option of document.querySelectorAll('#kind li'))
  option.addEventListener('click', () => { document.getElementById('kind-shown').textContent = option.textContent;
                                           kind.classList.remove('open'); });
// Opens on pointerdown and cancels it, as pointer-first menu libraries do; it toggles on mousedown as well, which a
// real press never sends after a cancelled pointerdown.
const toggle = () => { events.push('pay:toggle'); pay.classList.toggle('open'); };
pay.addEventListener('pointerdown', event => { if (event.target.closest('li')) return; event.preventDefault(); toggle(); });
pay.addEventListener('mousedown', event => { if (!event.target.closest('li')) toggle(); });
for (const option of document.querySelectorAll('#pay li'))
  option.addEventListener('pointerdown', () => { document.getElementById('pay-shown').textContent = option.textContent;
                                                 pay.classList.remove('open'); });
</script>"""


@contextmanager
def _site():
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802 - BaseHTTPRequestHandler protocol name
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(DROPDOWN.encode())

        def log_message(self, *_args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()


@pytest.mark.integration
@pytest.mark.asyncio
async def test_with_the_pane_open_a_click_opens_a_custom_dropdown_and_chooses_an_option(monkeypatch):
    if os.environ.get("CORSIA_BROWSER_E2E") != "1":
        pytest.skip("set CORSIA_BROWSER_E2E=1 in the isolated host browser environment")
    thread_id = f"shared-dropdown-{uuid4().hex}"
    owner = BrowserSessionOwner(namespace="corsia-shared-dropdown", instance_key=uuid4().hex)
    monkeypatch.setattr(browser_session_commands, "emit_product_event", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(browser_dom_write, "emit_product_event", lambda *_args, **_kwargs: None)
    browser_control.pane_connected(thread_id, "pane")
    try:
        with _site() as origin:
            opened = await owner.run(thread_id, ("open", f"{origin}/form.html"), show_window=True, session="new")
            assert not opened.startswith("Error:"), opened
            for picker, option in (("#state", "#or"), ("#kind", "#part"), ("#pay", "#monthly")):
                assert await owner.run(thread_id, ("click", picker), session="existing") == "ok"
                assert await cdp_value(owner, thread_id, f"document.querySelector('{picker}').classList.contains('open')")
                assert await owner.run(thread_id, ("click", option), session="existing") == "ok"
            chosen = await cdp_value(owner, thread_id, "[shown.textContent, document.getElementById('kind-shown')"
                                                       ".textContent, document.getElementById('pay-shown').textContent,"
                                                       " document.querySelectorAll('.open').length]")
            assert chosen == ["Oregon", "Part time", "Monthly", 0]
            assert await cdp_value(owner, thread_id, "events") == ["state:open", "kind:open", "pay:toggle"]
    finally:
        browser_control.pane_disconnected(thread_id, "pane")
        await owner.close_thread(thread_id)
