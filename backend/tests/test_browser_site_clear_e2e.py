"""Real Chrome proof that clearing a site removes its service worker."""
import asyncio
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from uuid import uuid4

import pytest

from host_access import browser_cdp, browser_environment, browser_session_commands, browser_site_clear
from host_access.browser_sessions import BrowserSessionOwner
from tests.browser_target_timeline import Timeline

# #3776: the reopen after a site clear once stalled on `get cdp-url` with nothing in the log to say why.
# On a failure there, print the native daemon's own debug log and Chrome's target list.
# Temporary: delete these diagnostics, and the debug-mode daemon they need, once #3776's cause is
# found and fixed or #3776 is closed. Until then this test runs the daemon with AGENT_BROWSER_DEBUG=1,
# which the product does not set.


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        body = b"self.addEventListener('fetch', () => {});" if self.path == "/sw.js" else b"<title>Site</title>"
        self.send_response(200)
        self.send_header("Content-Type", "application/javascript" if self.path == "/sw.js" else "text/html")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args):
        pass


def _debug_environment(monkeypatch):
    """Have the native daemon write its debug log (<session>.log) into the owner's socket folder."""
    real = browser_environment.client_environment

    def with_debug(source, socket_dir, stream_port):
        env = real(source, socket_dir, stream_port)
        env["AGENT_BROWSER_DEBUG"] = "1"
        return env

    monkeypatch.setattr(browser_environment, "client_environment", with_debug)


def _daemon_log(socket_dir, session):
    if session is None:
        return "no running session to read a log for"
    try:
        lines = (socket_dir / f"{session}.log").read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError as exc:
        return f"daemon log unreadable: {type(exc).__name__}"
    # The whole log: it is this test's own session (one open, a site clear, one reopen), which wrote
    # 9 lines on agent-browser 0.31.2 with Chrome 152, and its first lines may be the ones that explain
    # a stall.
    return "\n".join(lines)


async def _target_list(browser_endpoint):
    """Chrome's own view of its targets, read past the daemon so a busy daemon can't hide it."""
    async def read():
        async with browser_cdp.CdpClient(browser_endpoint) as browser:
            return await browser.call("Target.getTargets")

    try:
        # Target.getTargets is a browser-wide call; BROWSER_CALL_TIMEOUT carries its basis.
        result = await asyncio.wait_for(read(), browser_cdp.BROWSER_CALL_TIMEOUT)
    except Exception as exc:  # diagnostics only: the original failure is re-raised below
        return f"target list unreadable: {type(exc).__name__}"
    return "\n".join(
        f"{row.get('type')} attached={row.get('attached')} {row.get('url')} {row.get('targetId')}"
        for row in result.get("targetInfos", []))


async def _print_browser_state(owner, name, browser_endpoint, timeline):
    # The runtime's record, whatever its state: a busy or failed session still has its log.
    runtime = owner._sessions.get(name)
    session = runtime.record.session if runtime is not None else None
    print(f"--- #3776 daemon log (session {session}) ---")
    print(_daemon_log(owner.socket_dir, session))
    print("--- #3776 Chrome targets ---")
    print(await _target_list(browser_endpoint))
    print("--- #3776 timeline ---")
    print("\n".join(timeline.rows))


@pytest.mark.integration
@pytest.mark.asyncio
async def test_site_clear_removes_service_worker(monkeypatch):
    if os.environ.get("CORSIA_BROWSER_E2E") != "1":
        pytest.skip("requires isolated host browser environment")
    _debug_environment(monkeypatch)
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    site = f"http://127.0.0.1:{server.server_port}"
    name = f"site-clear-{uuid4().hex}"
    owner = BrowserSessionOwner(namespace="corsia-site-clear", instance_key=uuid4().hex)
    timeline = Timeline()
    recorder = None
    try:
        await owner.run(name, ("open", site), session="new")
        endpoint = await owner.page_endpoint(name)
        async with browser_cdp.CdpClient(endpoint) as page:
            result = await page.call("Runtime.evaluate", expression="(async () => { await navigator.serviceWorker.register('/sw.js'); await navigator.serviceWorker.ready; return (await navigator.serviceWorker.getRegistrations()).length; })()", awaitPromise=True, returnByValue=True)
            assert result["result"]["value"] == 1
        browser_endpoint = await browser_session_commands.browser_endpoint(owner, name)
        recorder = asyncio.create_task(timeline.record(browser_endpoint))
        async with browser_cdp.CdpClient(browser_endpoint) as browser:
            await browser.call("Target.createTarget", url="about:blank")
        timeline.mark("test: clear")
        await browser_site_clear.clear(browser_endpoint, site)
        timeline.mark("test: open")
        try:
            await owner.run(name, ("open", site), session="existing")
        except Exception:
            timeline.mark("test: open failed")
            await _print_browser_state(owner, name, browser_endpoint, timeline)
            raise
        endpoint = await owner.page_endpoint(name)
        async with browser_cdp.CdpClient(endpoint) as page:
            result = await page.call("Runtime.evaluate", expression="navigator.serviceWorker.getRegistrations().then(rows => rows.length)", awaitPromise=True, returnByValue=True)
            assert result["result"]["value"] == 0
    finally:
        if recorder is not None:
            recorder.cancel()
        await owner.close_thread(name)
        server.shutdown()
        server.server_close()
        thread.join()
