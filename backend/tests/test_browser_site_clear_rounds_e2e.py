"""Real Chrome: an agent's next command answers after a site clear closes its page, round after round (#3776).

One round is what a grant end does to a live session: the agent's page shows the site, the site is cleared
(its pages are closed under the agent's daemon), and the agent's next command follows. The single-round test in
test_browser_site_clear_e2e.py stalled on that next command in about half of CI runs on Dec 10, with nothing in
its log to say why. This test repeats the round and records Chrome's own target events while it runs, so a stall
prints the order in which pages were created, attached, detached and closed around it.
"""
import asyncio
import json
import os
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from uuid import uuid4

import pytest
import websockets

from host_access import browser_cdp, browser_environment, browser_session_commands, browser_site_clear
from host_access.browser_sessions import BrowserSessionOwner

ROUNDS = 12
_EVENTS = ("Target.targetCreated", "Target.targetDestroyed", "Target.targetInfoChanged", "Target.targetCrashed")


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        body = b"self.addEventListener('fetch', () => {});" if self.path == "/sw.js" else b"<title>Site</title>"
        self.send_response(200)
        self.send_header("Content-Type", "application/javascript" if self.path == "/sw.js" else "text/html")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args):
        pass


class Timeline:
    """Chrome's target events and the test's own steps, in arrival order, with seconds since the start."""

    def __init__(self):
        self.start = time.monotonic()
        self.rows: list[str] = []

    def mark(self, text: str) -> None:
        self.rows.append(f"{time.monotonic() - self.start:8.3f} {text}")

    async def record(self, endpoint: str) -> None:
        async with websockets.connect(endpoint, max_size=2**22) as socket:
            await socket.send(json.dumps({"id": 1, "method": "Target.setDiscoverTargets", "params": {"discover": True}}))
            async for raw in socket:
                message = json.loads(raw)
                if message.get("method") not in _EVENTS:
                    continue
                params = message.get("params", {})
                info = params.get("targetInfo", params)
                self.mark(f"chrome {message['method'].split('.')[1]} {info.get('type')} {str(info.get('targetId'))[:8]}"
                          f" attached={info.get('attached')} opener={str(info.get('openerId'))[:8]} {info.get('url')}")


def _debug_environment(monkeypatch):
    """Have the native daemon write its debug log (<session>.log) into the owner's socket folder."""
    real = browser_environment.client_environment

    def with_debug(source, socket_dir, stream_port):
        env = real(source, socket_dir, stream_port)
        env["AGENT_BROWSER_DEBUG"] = "1"
        return env

    monkeypatch.setattr(browser_environment, "client_environment", with_debug)


async def _register_worker(owner, name):
    async with browser_cdp.CdpClient(await owner.page_endpoint(name)) as page:
        result = await page.call("Runtime.evaluate", expression="(async () => { await navigator.serviceWorker.register('/sw.js'); await navigator.serviceWorker.ready; return location.href; })()", awaitPromise=True, returnByValue=True)
    assert result["result"].get("value", "").startswith("http://127.0.0.1:"), result


@pytest.mark.integration
@pytest.mark.asyncio
async def test_each_command_after_a_site_clear_answers(monkeypatch):
    if os.environ.get("CORSIA_BROWSER_E2E") != "1":
        pytest.skip("requires isolated host browser environment")
    _debug_environment(monkeypatch)
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    site = f"http://127.0.0.1:{server.server_port}"
    name = f"site-clear-rounds-{uuid4().hex}"
    owner = BrowserSessionOwner(namespace="corsia-site-clear-rounds", instance_key=uuid4().hex)
    timeline = Timeline()
    recorder = None
    try:
        await owner.run(name, ("open", site), session="new")
        endpoint = await browser_session_commands.browser_endpoint(owner, name)
        recorder = asyncio.create_task(timeline.record(endpoint))
        await asyncio.sleep(0.5)
        for round_number in range(ROUNDS):
            await _register_worker(owner, name)
            current = await _current(owner, name)
            timeline.mark(f"test round {round_number}: daemon page {current}; outside page, clear")
            # As in the single-round test: a page opened from outside the daemon, then the clear at once.
            # The daemon takes a new page as its current one (CI, Dec 10); with a 14 ms gap here all 12
            # rounds answered, while the single-round test, which has no gap, stalled in about half its runs.
            async with browser_cdp.CdpClient(endpoint) as browser:
                await browser.call("Target.createTarget", url="about:blank")
            await browser_site_clear.clear(endpoint, site)
            timeline.mark(f"test round {round_number}: open")
            try:
                await owner.run(name, ("open", site), session="existing")
            except Exception:
                timeline.mark(f"test round {round_number}: open failed")
                await _after_stall(owner, name, timeline)
                raise
            timeline.mark(f"test round {round_number}: open answered, daemon page {await _current(owner, name)}")
    finally:
        if recorder is not None:
            recorder.cancel()
        print("--- #3776 timeline ---")
        print("\n".join(timeline.rows))
        await owner.close_thread(name)
        server.shutdown()
        server.server_close()
        thread.join()


async def _current(owner, name):
    """The daemon's current page, as the first 8 characters of its target id (the timeline's form)."""
    return (await owner.page_endpoint(name)).rsplit("/", 1)[-1][:8]


async def _after_stall(owner, name, timeline):
    """Whether the daemon answers once given longer: a slow daemon and a stuck one look alike at 10 s."""
    runtime = owner._sessions.get(name)
    for wait in (5, 20):
        await asyncio.sleep(wait)
        try:
            await asyncio.wait_for(browser_session_commands.browser_endpoint(owner, name), 15)
            timeline.mark(f"test: cdp-url answered after a further {wait} s")
            break
        except Exception as exc:  # diagnostics only: the stall is re-raised by the caller
            timeline.mark(f"test: cdp-url still unanswered after a further {wait} s ({type(exc).__name__})")
    session = runtime.record.session if runtime is not None else None
    try:
        log = (owner.socket_dir / f"{session}.log").read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        log = f"daemon log unreadable: {type(exc).__name__}"
    print(f"--- #3776 daemon log (session {session}) ---\n{log}")
