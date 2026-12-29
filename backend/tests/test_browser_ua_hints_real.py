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

# Each kind of worker and worklet a page can start says so to the server from the page, once it has run.
WORKERS = """<!doctype html><script>
const ran = kind => fetch('/ran?' + kind), start = (worker, kind) => { worker.onmessage = () => ran(kind) };
start(new Worker('/plain.js'), 'plain');
start(new Worker(URL.createObjectURL(new Blob(['postMessage(1)']))), 'blob');
start(new Worker('/plain.js', {type: 'module'}), 'module');
start(new Worker('/nests.js'), 'nested');
new SharedWorker('/shared.js').port.onmessage = () => ran('shared');
navigator.serviceWorker.onmessage = () => ran('service');
navigator.serviceWorker.register('/service.js').then(() => navigator.serviceWorker.ready).then(on => on.active.postMessage(1));
new AudioContext().audioWorklet.addModule('/audio.js').then(() => ran('audio'));
CSS.paintWorklet.addModule('/paint.js').then(() => ran('paint'));
</script><iframe src='http://localhost:%d/framed'></iframe>"""
SCRIPTS = {
    '/plain.js': 'postMessage(1)', '/nests.js': "new Worker('/plain.js').onmessage = () => postMessage(1)",
    '/shared.js': 'onconnect = event => event.ports[0].postMessage(1)',
    '/service.js': 'onmessage = event => event.source.postMessage(1)',
    '/audio.js': "registerProcessor('p', class extends AudioWorkletProcessor { process() { return true } })",
    '/paint.js': "registerPaint('p', class { paint() {} })",
}
FRAMED = "<script>new Worker('/plain.js').onmessage = () => fetch('/ran?framed')</script>"
KINDS = {'plain', 'blob', 'module', 'nested', 'shared', 'service', 'audio', 'paint', 'framed'}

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


@contextmanager
def _served(page: str):
    """One page on localhost, which Chrome counts as secure, so the page may ask for a passkey."""
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802 - BaseHTTPRequestHandler protocol name
            self.send_response(200)
            self.send_header('Content-Type', 'text/html')
            self.end_headers()
            self.wfile.write(page.encode())

        def log_message(self, *_args):
            pass

    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f'http://localhost:{server.server_port}/'
    finally:
        server.shutdown()


@contextmanager
def _worker_site():
    """One loopback server with the WORKERS page and its cross-site frame, and the set of kinds that have run."""
    ran: set[str] = set()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802 - BaseHTTPRequestHandler protocol name
            url = urlsplit(self.path)
            if url.path == '/ran':
                ran.add(url.query)
            pages = {'/workers': WORKERS % self.server.server_port, '/framed': FRAMED}
            body = (SCRIPTS.get(url.path) or pages.get(url.path, '')).encode()
            self.send_response(200)
            self.send_header('Content-Type', 'text/javascript' if url.path in SCRIPTS else 'text/html')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args):
            pass

    class Server(ThreadingHTTPServer):
        # The page asks for everything at once. With Python's queue of 5 a request was now and then lost, and a worker
        # looked as if it had not run, in a Chrome with nothing attached too.
        request_queue_size = 128

    server = Server(('127.0.0.1', 0), Handler)
    Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f'http://127.0.0.1:{server.server_port}', ran
    finally:
        server.shutdown()


async def _launch(tmp_path: Path, *, details: bool = True, site_profile: str | None = None) -> ChromeProcess:
    """A headless Chrome; without ``details`` its keeper sets no version details."""
    executable = str(Path(os.environ['CORSIA_NATIVE_CHROME_BINARY']).resolve(strict=True))
    ua = browser_launch.user_agent(await asyncio.to_thread(browser_launch.chrome_major, executable)) if details else None
    assert ua is not None or not details
    return await ChromeProcess.launch(executable, profile=str(tmp_path / 'chrome-profile'), headless=True, ua=ua,
                                      record=(tmp_path, 'session123456'), site_profile=site_profile)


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


@pytest.mark.parametrize('watched', [False, True])
@pytest.mark.parametrize('details', [True, False])
async def test_every_kind_of_worker_a_page_starts_runs(tmp_path, details, watched):
    """``watched``: the agents' browser tool also takes all that opens under the page, as it does on every page."""
    chrome = await _launch(tmp_path, details=details, site_profile=None if details else str(tmp_path / 'chrome-profile'))
    try:
        assert chrome.keeper is not None
        with _worker_site() as (origin, ran):
            async with browser_cdp.CdpClient(chrome.endpoint) as agent:
                page = (await agent.call('Target.createTarget', url='about:blank'))['targetId']
                session = (await agent.call('Target.attachToTarget', targetId=page, flatten=True))['sessionId']
                if watched:
                    await agent.call_in(session, 'Target.setAutoAttach', autoAttach=True, waitForDebuggerOnStart=False, flatten=True)
                await agent.call_in(session, 'Page.navigate', url=f'{origin}/workers')
                await _until(lambda: ran >= KINDS)
        assert ran == KINDS, sorted(KINDS - ran)
    finally:
        await chrome.close()


PASSKEY = """<!doctype html><button style="position:fixed;left:0;top:0;width:200px;height:200px" onclick="taps++">tap</button>
<button style="position:fixed;left:220px;top:0;width:200px;height:200px" onclick="ask()">passkey</button><script>
let taps = 0, passkey = 'not asked';
const ask = () => { passkey = 'waiting'; navigator.credentials.get({publicKey: {challenge: new Uint8Array(32), rpId: 'localhost',
  timeout: 10000}}).then(() => { passkey = 'used' }, error => { passkey = error.name }) };
</script>"""


async def test_taps_reach_a_page_that_waits_for_a_passkey_and_its_request_ends(tmp_path):
    """Chrome's own passkey dialog, which nobody sees here, would take every tap until the request ends.

    Each tap goes as the pane sends it: every part on a connection of its own, before the page asks and while it waits.
    """
    async def says(expression: str) -> object:
        async with browser_cdp.CdpClient(page) as cdp:
            return (await cdp.call('Runtime.evaluate', expression=expression, returnByValue=True))['result']['value']

    async def tap(x: int) -> None:
        for kind in ('mouseMoved', 'mousePressed', 'mouseReleased'):
            pressed = {} if kind == 'mouseMoved' else {'button': 'left', 'clickCount': 1}
            await browser_cdp.dispatch_mouse_event(page, {'eventType': kind, 'x': x, 'y': 100, **pressed})

    async def until(expression: str, value: object, seconds: float) -> object:
        for _ in range(int(seconds * 5)):
            if (said := await says(expression)) == value:
                break
            await asyncio.sleep(0.2)
        return said

    chrome = await _launch(tmp_path)
    try:
        with _served(PASSKEY) as origin:
            async with browser_cdp.CdpClient(chrome.endpoint) as agent:
                target = (await agent.call('Target.createTarget', url=origin))['targetId']
                address = urlsplit(chrome.endpoint)
                page = f'{address.scheme}://{address.netloc}/devtools/page/{target}'
                assert await until('document.readyState + typeof ask', 'completefunction', 15) == 'completefunction'
                await tap(100)
                assert await until('taps', 1, 5) == 1
                await tap(320)
                assert await until('passkey', 'waiting', 5) == 'waiting'
                await tap(100)
                assert await until('taps', 2, 5) == 2 and await says('passkey') == 'waiting'
                # Chrome ends it at the page's own limit, so the site can offer another way in.
                assert await until('passkey', 'NotAllowedError', 20) == 'NotAllowedError'
    finally:
        await chrome.close()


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
    """The agents' browser tool does so while the keeper holds the frame; Chrome then refuses the keeper's release.

    Now and then Chrome takes the release after all. So a fresh page is opened until it has refused one, and every
    page has to load all its frames either way.
    """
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
                for _ in range(5):
                    page = (await agent.call('Target.createTarget', url=f'{origin}/outer'))['targetId']
                    session = (await agent.call('Target.attachToTarget', targetId=page, flatten=True))['sessionId']
                    await asyncio.wait_for(held.wait(), 15)
                    await agent.call_in(session, 'Target.setAutoAttach', autoAttach=True, waitForDebuggerOnStart=False, flatten=True)
                    watched.set()
                    await _until(lambda: {'outer', 'left', 'right', 'nested'} <= reports.keys())
                    assert {'outer', 'left', 'right', 'nested'} <= reports.keys(), sorted(reports)
                    if -32001 in refused:
                        break
                    await agent.call('Target.closeTarget', targetId=page)
                    for used in (held, watched, reports):
                        used.clear()
        assert -32001 in refused  # the case this test is for: the keeper's release came too late
    finally:
        await chrome.close()
