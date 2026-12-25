"""A closed session's page never reaches the next session on the saved profile (macOS, real Chrome; #3834).

Session A's browser is closed the way host-access isolation closes every browser (PROCESS_OWNER.close_browser)
while its page holds a filled form. Chrome's record of that page must be gone once the browser has closed. Session B
then launches the same saved profile, which Chrome starts with --restore-last-session. B's browser must hold nothing
of A's page, then or in the seconds after, and must still hold the session cookie A's site set: the reason the flag
is kept. A browser that was killed instead leaves the record behind, and the next start must not bring its page back.
The native agent-browser daemon is the synthetic one; Chrome, its profile and its CDP are real.
"""
import asyncio
import os
import signal
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread

import pytest

from host_access import browser_cdp, browser_chrome, browser_cli, browser_executables, browser_launch
from host_access.browser_cdp_targets import page_targets
from host_access.processes import PROCESS_OWNER
from tests.browser_process_fixture import synthetic_browser  # noqa: F401

CHROME = browser_executables.SYSTEM_CHROME
# The fixture replaces Chrome's launch with a stand-in; this test puts the real one back.
_REAL_LAUNCH = browser_chrome.ChromeProcess.launch
# How long B's browser is watched after its launch: a tab Chrome restores late must not appear either.
_WATCH_SECONDS = 3.0

pytestmark = [
    pytest.mark.skipif(sys.platform != "darwin", reason="saved profiles are macOS-only"),
    pytest.mark.skipif(not CHROME.exists(), reason="Google Chrome is not installed"),
    pytest.mark.skipif(os.getloadavg()[0] > 32, reason="host load above 32: no real Chrome"),
]


class _Form(BaseHTTPRequestHandler):
    def do_GET(self):
        body = b"<title>A's form</title><form><input name='note' value='filled by A'></form>"
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        # A session cookie (no Expires), as a session-cookie sign-in sets.
        self.send_header("Set-Cookie", "kept=by-a; Path=/")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args):
        pass


async def _urls(endpoint):
    return [target.get("url", "") for target in await asyncio.to_thread(page_targets, endpoint)]


async def _open_in_first_page(endpoint, url):
    """Navigate the browser's own first page, as A's agent would have, and wait until it shows ``url``."""
    pages = await asyncio.to_thread(page_targets, endpoint)
    if pages:
        async with browser_cdp.CdpClient(pages[0]["webSocketDebuggerUrl"]) as cdp:
            await cdp.call("Page.navigate", url=url)
    else:
        async with browser_cdp.CdpClient(endpoint) as cdp:
            await cdp.call("Target.createTarget", url=url)
    deadline = time.monotonic() + 15
    while url not in await _urls(endpoint):
        assert time.monotonic() < deadline, "A's page never showed the form"
        await asyncio.sleep(0.1)


async def _recorded(sessions, url):
    """Wait until Chrome, which writes its record of open pages some seconds behind, has ``url`` in it."""
    deadline = time.monotonic() + 30
    while not (sessions.is_dir() and any(url.encode() in item.read_bytes() for item in sessions.iterdir())):
        assert time.monotonic() < deadline, "Chrome never recorded the open page; without this the test proves nothing"
        await asyncio.sleep(0.25)


async def _never_shows(endpoint, url):
    deadline = time.monotonic() + _WATCH_SECONDS
    while True:
        urls = await _urls(endpoint)
        assert not any(item.startswith(url) for item in urls), f"the new browser holds the last one's page: {urls}"
        if time.monotonic() > deadline:
            return
        await asyncio.sleep(0.25)


@pytest.fixture
def saved_profile_browser(synthetic_browser, monkeypatch):
    """The synthetic session owner with a real Chrome on a saved profile, and the address of a form page."""
    fake = synthetic_browser
    monkeypatch.setattr(browser_chrome.ChromeProcess, "launch", _REAL_LAUNCH)
    monkeypatch.setattr(browser_cli, "chrome_executable", lambda: (str(CHROME), "system"))
    monkeypatch.setattr(browser_launch, "chrome_major", lambda chrome: "154")
    monkeypatch.setattr(browser_launch, "_owner_key", lambda thread_id: "restore-proof-owner")
    monkeypatch.setattr(PROCESS_OWNER, "browser_sessions", lambda: fake.owner)
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Form)
    Thread(target=server.serve_forever, daemon=True).start()
    yield fake, f"http://127.0.0.1:{server.server_port}/form"
    server.shutdown()
    server.server_close()


async def test_a_closed_sessions_page_never_reaches_the_next_session_on_the_saved_profile(saved_profile_browser):
    fake, form = saved_profile_browser
    try:
        await fake.owner.run("a", ["open", "about:blank"])
        profile = fake.owner._sessions["a"].record.profile
        assert profile == str(browser_launch.profile_dir("a"))
        await _open_in_first_page(fake.owner._sessions["a"].chrome.endpoint, form)
        sessions = Path(profile) / "Default" / "Sessions"
        await _recorded(sessions, form)
        # The close host-access isolation makes for every browser of the person (browser_isolation.py).
        await PROCESS_OWNER.close_browser("a")
        assert "a" not in fake.owner._sessions
        assert not sessions.exists(), "the closed browser left its record of open pages"

        await fake.owner.run("b", ["open", "about:blank"])
        b = fake.owner._sessions["b"]
        assert b.record.profile == profile
        async with browser_cdp.CdpClient(b.chrome.endpoint) as cdp:
            cookies = (await cdp.call("Storage.getCookies")).get("cookies", [])
        assert any(cookie.get("name") == "kept" and cookie.get("session") for cookie in cookies), (
            "B's browser lost the session cookie A's site set")
        await _never_shows(b.chrome.endpoint, form)
    finally:
        await fake.owner.shutdown()
    assert not sessions.exists(), "shutting down left the record of open pages"


async def test_a_killed_browsers_page_never_reaches_the_next_browser_on_the_saved_profile(saved_profile_browser):
    fake, form = saved_profile_browser
    try:
        await fake.owner.run("a", ["open", "about:blank"])
        first = fake.owner._sessions["a"]
        await _open_in_first_page(first.chrome.endpoint, form)
        sessions = Path(first.record.profile) / "Default" / "Sessions"
        await _recorded(sessions, form)
        os.killpg(first.chrome.process.pid, signal.SIGKILL)
        await asyncio.wait_for(first.chrome.process.wait(), 10)
        assert any(sessions.iterdir()), "nothing was left for the next start to delete"

        await fake.owner.run("a", ["open", "about:blank"])
        second = fake.owner._sessions["a"]
        assert second is not first and second.record.profile == first.record.profile
        await _never_shows(second.chrome.endpoint, form)
    finally:
        await fake.owner.shutdown()
    assert not sessions.exists(), "shutting down left the record of open pages"
