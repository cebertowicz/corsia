"""Headless Chrome fills its version details on every tab, popup and cross-site frame (#3897), on real Chrome.

Pages report what they see to a loopback server; no outside site is contacted.
"""
from __future__ import annotations

import asyncio
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
from threading import Thread
from urllib.parse import parse_qs, urlsplit

import pytest

from host_access import browser_cdp, browser_launch, browser_ua_hints
from host_access.browser_chrome import ChromeProcess
from host_access.browser_ua_hints import PageKeeper

pytestmark = [pytest.mark.integration, pytest.mark.skipif(
    os.environ.get('CORSIA_NATIVE_BROWSER_TEST') != '1', reason='explicit native-browser job only',
)]

REPORT = """<script>(async () => {
  const d = navigator.userAgentData;
  const high = d ? await d.getHighEntropyValues(['fullVersionList', 'platformVersion', 'architecture', 'uaFullVersion', 'formFactors', 'bitness']) : null;
  await fetch('/report?' + new URLSearchParams({where: WHERE, v: JSON.stringify(high)}));
})()</script>"""

# A page with two cross-site frames side by side, one of them holding a third site's frame.
FRAMES = {'outer': (('localhost', 'left'), ('other.localhost', 'right')), 'left': (('third.localhost', 'nested'),)}


@contextmanager
def _site():
    """One loopback server under several site names: a page with a cross-site frame and a popup, and the FRAMES page."""
    reports: dict[str, dict] = {}
    headers: dict[str, dict] = {}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802 - BaseHTTPRequestHandler protocol name
            url = urlsplit(self.path)
            if url.path == '/report':
                query = parse_qs(url.query)
                reports[query['where'][0]] = json.loads(query['v'][0]) or {}
                body = b'ok'
            else:
                where = url.path.strip('/')
                headers[where] = {k.lower(): v for k, v in self.headers.items() if k.lower().startswith('sec-ch-ua')}
                port = self.server.server_port
                extra = ''.join(f"<iframe src='http://{host}:{port}/{name}'></iframe>" for host, name in FRAMES.get(where, ()))
                if where == 'main':
                    extra = (f"<iframe src='http://localhost:{port}/frame'></iframe>"
                             "<script>window.open('/popup')</script>")
                body = f"<!doctype html><script>const WHERE='{where}'</script>{REPORT}{extra}".encode()
            self.send_response(200)
            self.send_header('Content-Type', 'text/html')
            self.send_header('Accept-CH', 'Sec-CH-UA-Full-Version-List, Sec-CH-UA-Platform-Version, Sec-CH-UA-Arch')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args):
            pass

    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f'http://127.0.0.1:{server.server_port}', reports, headers
    finally:
        server.shutdown()


async def _launch(tmp_path: Path) -> ChromeProcess:
    executable = str(Path(os.environ['CORSIA_NATIVE_CHROME_BINARY']).resolve(strict=True))
    ua = browser_launch.user_agent(await asyncio.to_thread(browser_launch.chrome_major, executable))
    assert ua is not None
    return await ChromeProcess.launch(executable, profile=str(tmp_path / 'chrome-profile'), headless=True, ua=ua,
                                      record=(tmp_path, 'session123456'))


async def _until(check, seconds: float = 15) -> None:
    for _ in range(int(seconds * 10)):
        if check():
            return
        await asyncio.sleep(0.1)


async def test_every_tab_popup_and_cross_site_frame_sees_the_full_details(tmp_path):
    chrome = await _launch(tmp_path)
    try:
        assert chrome.keeper is not None
        with _site() as (origin, reports, headers):
            async with browser_cdp.CdpClient(chrome.endpoint) as agent:  # stands in for the agent's own connection
                full = (await agent.call('Browser.getVersion'))['product'].rsplit('/', 1)[-1]
                await agent.call('Target.createTarget', url=f'{origin}/main')
                await _until(lambda: {'main', 'frame', 'popup'} <= reports.keys())
        assert {'main', 'frame', 'popup'} <= reports.keys(), reports
        for where in ('main', 'frame', 'popup'):
            seen = reports[where]
            assert full in [brand['version'] for brand in seen['fullVersionList']], (where, seen)
            assert seen['platformVersion'].count('.') == 2 and seen['architecture'] in {'arm', 'x86'}, (where, seen)
            assert seen['uaFullVersion'] == full and seen['formFactors'] == ['Desktop'] and seen['bitness'] == '64', (where, seen)
        # Sent with requests too, once the site asks for them (the popup loads after the page's Accept-CH).
        assert full in headers['popup'].get('sec-ch-ua-full-version-list', ''), headers
    finally:
        await chrome.close()
    assert chrome.keeper is None


async def test_a_held_frame_is_released_when_its_keeper_goes(tmp_path, monkeypatch):
    """A keeper that never resumes a frame (it failed, or the server stopped) still can't leave it held."""
    fill = PageKeeper._fill

    async def hold_frames(self, target, parent=None):
        if (target.get('targetInfo') or {}).get('type') != 'iframe':
            await fill(self, target, parent)
    monkeypatch.setattr(PageKeeper, '_fill', hold_frames)
    chrome = await _launch(tmp_path)
    try:
        with _site() as (origin, reports, _headers):
            async with browser_cdp.CdpClient(chrome.endpoint) as agent:
                await agent.call('Target.createTarget', url=f'{origin}/main')
                await _until(lambda: 'frame' in reports, seconds=3)
                assert 'main' in reports and 'frame' not in reports  # the cross-site frame waits for its details
                assert chrome.keeper is not None
                await chrome.keeper.stop()
                chrome.keeper = None
                await _until(lambda: 'frame' in reports)
        assert 'frame' in reports
    finally:
        await chrome.close()


async def test_a_frame_loads_when_another_connection_starts_watching_its_page(tmp_path, monkeypatch):
    """The agents' browser tool does so while the keeper holds the frame; Chrome then refuses the keeper's release."""
    fill, held, watched, refused = PageKeeper._fill, asyncio.Event(), asyncio.Event(), []

    async def late(self, target, parent=None):
        if (target.get('targetInfo') or {}).get('type') == 'iframe' and target.get('waitingForDebugger'):
            held.set()
            await asyncio.wait_for(watched.wait(), 10)
        await fill(self, target, parent)
    monkeypatch.setattr(PageKeeper, '_fill', late)
    monkeypatch.setattr(browser_ua_hints.log, 'debug', lambda _message, *args: refused.append(args[-1]))
    chrome = await _launch(tmp_path)
    try:
        assert chrome.keeper is not None
        with _site() as (origin, reports, _headers):
            async with browser_cdp.CdpClient(chrome.endpoint) as agent:
                page = (await agent.call('Target.createTarget', url=f'{origin}/outer'))['targetId']
                session = (await agent.call('Target.attachToTarget', targetId=page, flatten=True))['sessionId']
                await asyncio.wait_for(held.wait(), 15)
                await agent.call_in(session, 'Target.setAutoAttach', autoAttach=True, waitForDebuggerOnStart=False, flatten=True)
                watched.set()
                await _until(lambda: {'outer', 'left', 'right', 'nested'} <= reports.keys())
        assert -32001 in refused  # the case this test is for: the keeper's release came too late
        assert {'outer', 'left', 'right', 'nested'} <= reports.keys(), sorted(reports)
    finally:
        await chrome.close()
