"""Real agent-browser proof: with the person's pane open, an agent's fill into a field the page reformats.

Claim forms often reformat an amount or a date from their own input or change handler (325 becomes $325.00). With
the pane open an agent's fill is a page-context write, which used to refuse such a field as one that "didn't keep the
value" although the page showed the amount. The write now reports that the page changed the value, without calling it
done and without returning the value, and the agent reads the field from its next snapshot. A field that formats only
on blur keeps exactly what was sent (the write never moves focus, so it never blurs), an emptied field is still
refused, and none of this submits the form or moves the person's focus.

CORSIA_BROWSER_E2E=1 ... python -m pytest backend/tests/test_browser_shared_reformat_e2e.py -m integration
CI runs this file in browser-native.yml.
"""
from __future__ import annotations

import os
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from uuid import uuid4

import pytest

from host_access import browser_control, browser_dom_write
from host_access.browser_sessions import BrowserSessionOwner
from tests.test_browser_shared_e2e import cdp_value

CLAIM = """<!doctype html><title>Claim fixture</title>
<form id=claim>
  <label>Name <input id=user value=person></label>
  <label>Amount <input id=on-change></label>
  <label>Amount on leave <input id=on-blur></label>
  <label>Code <input id=cleared></label>
  <button>Submit claim</button>
</form>
<script>
window.submits = 0;
const money = field => { const n = Number(field.value.replace(/[^0-9.]/g, '')); if (field.value) field.value = '$' + n.toFixed(2); };
document.getElementById('on-change').addEventListener('change', event => money(event.target));
document.getElementById('on-blur').addEventListener('blur', event => money(event.target));
document.getElementById('cleared').addEventListener('input', event => { event.target.value = ''; });
document.getElementById('claim').addEventListener('submit', event => { event.preventDefault(); window.submits++; });
</script>"""


@contextmanager
def _site():
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802 - BaseHTTPRequestHandler protocol name
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(CLAIM.encode())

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
async def test_with_the_pane_open_a_fill_the_page_reformats_says_so_and_the_snapshot_shows_the_value(monkeypatch):
    if os.environ.get("CORSIA_BROWSER_E2E") != "1":
        pytest.skip("set CORSIA_BROWSER_E2E=1 in the isolated host browser environment")
    thread_id = f"shared-reformat-{uuid4().hex}"
    owner = BrowserSessionOwner(namespace="corsia-shared-reformat", instance_key=uuid4().hex)
    outcomes = []
    monkeypatch.setattr(browser_dom_write, "emit_product_event",
                        lambda _surface, action, **kwargs: outcomes.append((action, kwargs["properties"].get("reason"))))
    browser_control.pane_connected(thread_id, "pane")
    try:
        with _site() as origin:
            opened = await owner.run(thread_id, ("open", f"{origin}/claim.html"), show_window=True, session="new")
            assert not opened.startswith("Error:"), opened
            await cdp_value(owner, thread_id, "document.getElementById('user').focus(); null")
            changed = await owner.run(thread_id, ("fill", "#on-change", "325"), session="existing")
            assert changed == browser_dom_write.PAGE_CHANGED_VALUE
            assert await owner.run(thread_id, ("fill", "#on-blur", "325"), session="existing") == "ok"
            with pytest.raises(browser_dom_write.DomWriteRefused, match="the field didn't keep the value"):
                await owner.run(thread_id, ("fill", "#cleared", "325"), session="existing")
            page = await cdp_value(owner, thread_id, (
                "({ changed: document.getElementById('on-change').value, blurred: document.getElementById('on-blur').value,"
                " cleared: document.getElementById('cleared').value, submits: window.submits,"
                " active: document.activeElement.id })"))
            assert page == {"changed": "$325.00", "blurred": "325", "cleared": "", "submits": 0, "active": "user"}
            # The reply never carries the value; the agent's next snapshot does.
            assert "$325.00" not in changed
            snapshot = await owner.run(thread_id, ("snapshot", "-i"), session="existing")
            assert "$325.00" in snapshot, snapshot
            assert outcomes == [("agent_write_page_changed", None), ("agent_write_refused", "rejected_value")]
    finally:
        browser_control.pane_disconnected(thread_id, "pane")
        await owner.close_thread(thread_id)
