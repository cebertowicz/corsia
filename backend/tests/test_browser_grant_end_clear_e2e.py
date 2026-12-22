"""Real Chrome: a saved-login grant's end clears its site from every running agent browser of the owner (#4087).

Two of the owner's agent threads have the site open with its sign-in cookie when the grant ends. On macOS the first
browser runs on the owner's saved profile and the second on a copy of it; on Linux both run on throwaway profiles.
Either way the clear reaches both browsers and reports ``cleared``, and neither keeps a page or a cookie on the site.
"""
import asyncio
import os
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from types import SimpleNamespace
from uuid import uuid4

import pytest

# The clear waits up to COMMAND_TIMEOUT (30 s) on each of two locks per browser, and two browsers hold the site.
CLEAR_BOUND = 4 * 30 + 10


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Set-Cookie", "sid=signed-in; Path=/; Max-Age=3600")
        self.end_headers()
        self.wfile.write(b"<title>Signed in</title>")

    def log_message(self, *_args):
        pass


async def _site_state(owner, thread, site):
    from host_access import browser_cdp, browser_session_commands
    endpoint = await browser_session_commands.browser_endpoint(owner, thread)
    async with browser_cdp.CdpClient(endpoint) as browser:
        targets = (await browser.call("Target.getTargets"))["targetInfos"]
        cookies = (await browser.call("Storage.getCookies"))["cookies"]
    pages = [row.get("url", "") for row in targets if row.get("type") == "page" and row.get("url", "").startswith(site)]
    return pages, [row["name"] for row in cookies if row.get("domain", "").lstrip(".") == "127.0.0.1"]


@pytest.mark.integration
@pytest.mark.asyncio
async def test_a_grant_end_clears_the_site_from_every_running_agent_browser(isolated_db, tmp_path, monkeypatch):
    if os.environ.get("CORSIA_BROWSER_E2E") != "1":
        pytest.skip("requires isolated host browser environment")
    from auth_fixtures import OWNER_USER
    from host_access import browser_grant_cleanup, browser_grant_effects, browser_grant_records
    from host_access.browser_sessions import BrowserSessionOwner
    from host_access.processes import PROCESS_OWNER
    from infra import app_loop, config
    from infra.database import get_db

    state = tmp_path / "state"
    state.mkdir()
    monkeypatch.setattr(config, "STATE_ROOT", state)
    first, second = f"grant-end-first-{uuid4().hex}", f"grant-end-second-{uuid4().hex}"
    db = get_db()
    for thread in (first, second):
        db.execute("INSERT INTO threads (id,user_id,title,created_at,updated_at) VALUES (?,?,?,?,?)",
                   (thread, OWNER_USER, "Grant end", "t", "t"))
    db.commit()
    db.close()
    owner = BrowserSessionOwner(namespace="corsia-grant-end", instance_key=uuid4().hex)
    monkeypatch.setattr(PROCESS_OWNER, "browser_sessions", lambda: owner)
    monkeypatch.setattr(app_loop, "_LOOP", asyncio.get_running_loop())
    outcomes = []
    emit = browser_grant_cleanup.emit_product_event

    def recorded(name, action, properties=None, **kwargs):
        if name == "browser_signout" and action == "site_clear" and properties:
            outcomes.append(properties.get("outcome"))
        return emit(name, action, properties=properties, **kwargs)
    monkeypatch.setattr(browser_grant_cleanup, "emit_product_event", recorded)
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    serving = Thread(target=server.serve_forever, daemon=True)
    serving.start()
    site = f"http://127.0.0.1:{server.server_port}"
    profile = browser_grant_effects.owner_profile(OWNER_USER)
    browser_grant_records.arm(profile, site)  # The person approved a saved-login fill on the site.
    try:
        for thread in (first, second):
            await asyncio.wait_for(owner.run(thread, ("open", site), session="new"), 60)
            assert await _site_state(owner, thread, site) == ([f"{site}/"], ["sid"]), thread
        held = [(owner._sessions[thread].record.profile, owner._sessions[thread].record.copy_of) for thread in (first, second)]
        # The shapes the clear must cover: the saved profile and a copy of it, or two throwaway profiles.
        assert held == ([(profile, None), (None, first)] if sys.platform != "linux" else [(None, None)] * 2)
        browser_grant_effects.end(SimpleNamespace(id=uuid4().hex, kind="login", site=site, user_id=OWNER_USER),
                                  lambda: None, "revoked")
        started = time.monotonic()
        while not outcomes or browser_grant_records.fenced(profile):
            assert time.monotonic() - started < CLEAR_BOUND, f"site clear unfinished: outcomes={outcomes}"
            await asyncio.sleep(0.1)
        assert outcomes == ["cleared"]
        assert "127.0.0.1" not in browser_grant_records.pending(profile)
        for thread in (first, second):
            assert await _site_state(owner, thread, site) == ([], []), thread
    finally:
        for thread in (first, second):
            await owner.close_thread(thread)
        server.shutdown()
        server.server_close()
        serving.join()
