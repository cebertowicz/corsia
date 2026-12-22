"""Real Chrome: a site clear blanks the site's frames inside other sites' pages and keeps those pages open.

The site is 127.0.0.1 and the pages around its frames are on localhost, which Chrome treats as another site. A "mark"
stands in for a sign-in: the site saves it, and each of its documents copies it to memory as it loads.
"""
import asyncio
import contextlib
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from uuid import uuid4

import pytest

from host_access import browser_cdp, browser_session_commands, browser_site_clear, browser_site_frames
from host_access.browser_session_state import CdpCallError
from host_access.browser_sessions import BrowserSessionOwner

SITE_FRAMES = {
    "/account": "",
    "/hangs": "setTimeout(() => { for (;;) {} }, 300)",
    "/asks": "addEventListener('beforeunload', event => { event.preventDefault(); event.returnValue = 'stay' })",
    "/to-blob": "location = URL.createObjectURL(new Blob(['<script>mark = localStorage.getItem(\"mark\")</' + 'script>'], {type: 'text/html'}))",
    "/to-blank": "setTimeout(() => { location = 'about:blank' }, 100)",
}
PUT_BACK = "<script>const f = document.querySelector('iframe'); let n = 0; f.onload = () => { if (n++) setTimeout(() => { f.src += '&' }) }</script>"
READ_MARK = "(() => { let saved = null; try { saved = localStorage.getItem('mark') } catch {} return String(window.mark || saved) })()"


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        port = self.server.server_port
        path, _, query = self.path.partition("?")
        site = f"http://127.0.0.1:{port}"
        if path in SITE_FRAMES:
            save = "localStorage.setItem('mark', 'yes');" if query.startswith("in") else ""
            body = f"<body style='margin:0;height:300px'><script>{save} mark = localStorage.getItem('mark'); {SITE_FRAMES[path]}</script>"
        elif path == "/middle":
            body = f"<iframe src='{site}/account?in'></iframe>"
        elif path == "/around":  # /around?account&hangs: one frame of the site for each name
            body = "<input id=typed>" + "".join({
                "sandboxed": f"<iframe sandbox='allow-scripts' src='{site}/account'></iframe>",
                "failed": "<iframe src='http://127.0.0.1:1/'></iframe>",
                "nested": f"<iframe src='http://other.localhost:{port}/middle'></iframe>",
                "again": f"<iframe src='{site}/account?in'></iframe>{PUT_BACK}",
            }.get(name, f"<iframe style='border:0' src='{site}/{name}?in'></iframe>") for name in query.split("&"))
        elif path == "/strict":
            body = f"<input id=typed><iframe src='{site}/account?in'></iframe>"
        elif path == "/second":
            body = f"<input id=typed><iframe src='http://second.site.localhost:{port}/account'></iframe>"
        elif path == "/later":
            body = f"<input id=typed><iframe src='{site}/account'></iframe>"  # does not sign itself in
        else:
            body = ""
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        if path == "/strict":  # allows frames from the site's address only
            self.send_header("Content-Security-Policy", f"frame-src {site}")
        self.end_headers()
        self.wfile.write(f"<!doctype html><title>{path}</title>{body}".encode())

    def log_message(self, *_args):
        pass


@contextlib.asynccontextmanager
async def running_browser():
    """The endpoint of a browser the product launched, with its own settings."""
    name = f"site-clear-frames-{uuid4().hex}"
    owner = BrowserSessionOwner(namespace="corsia-site-clear-frames", instance_key=uuid4().hex)
    try:
        await owner.run(name, ("open", "about:blank"), session="new")
        yield await browser_session_commands.browser_endpoint(owner, name)
    finally:
        await owner.close_thread(name)


@contextlib.asynccontextmanager
async def site_and_browser():
    if os.environ.get("CORSIA_BROWSER_E2E") != "1":
        pytest.skip("requires isolated host browser environment")
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        async with running_browser() as endpoint, browser_cdp.CdpClient(endpoint) as browser:
            yield server.server_port, endpoint, browser
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


async def targets(browser, kind):
    return [row for row in (await browser.call("Target.getTargets"))["targetInfos"] if row["type"] == kind]


async def evaluate(browser, target, expression):
    session = (await browser.call("Target.attachToTarget", targetId=target, flatten=True))["sessionId"]
    result = await asyncio.wait_for(
        browser.call_in(session, "Runtime.evaluate", expression=expression, returnByValue=True), 5)
    return result["result"].get("value")


async def until(read, expected):
    for _ in range(50):
        if (value := await read()) == expected:
            return
        await asyncio.sleep(0.1)
    raise AssertionError(value)


async def frames_in(browser, page):
    rows = await targets(browser, "page") + await targets(browser, "iframe")
    return [row for row in rows if row["type"] == "iframe" and browser_site_frames.page_of(row["targetId"], rows) == page]


async def open_page(browser, url, frames):
    """Open the page, wait for its frames, and type into it."""
    page = (await browser.call("Target.createTarget", url=url))["targetId"]
    for _ in range(100):
        await asyncio.sleep(0.1)
        if len(await frames_in(browser, page)) == frames and await evaluate(browser, page, "document.readyState") == "complete":
            break
    else:
        raise AssertionError(f"{url} did not load {frames} frames: {await frames_in(browser, page)}")
    await asyncio.sleep(0.6)  # past the frames' own moves: to a blob: or about:blank address, or into the hang
    await evaluate(browser, page, "document.getElementById('typed').value = 'half typed'")
    return page


async def typed(browser, page):
    assert page in [row["targetId"] for row in await targets(browser, "page")], "the page closed"
    return await evaluate(browser, page, "document.getElementById('typed').value")


async def site_frames(browser, page):
    async def call(method, *, session=None, **params):
        return await asyncio.wait_for(browser.call_in(session, method, **params), 5)

    def origin(url):
        return browser_site_clear._origin(url, "127.0.0.1")
    return [frame for row in await frames_in(browser, page)
            if (frame := await browser_site_frames.read(call, row, origin)) is not None]


@pytest.mark.integration
@pytest.mark.asyncio
async def test_a_clear_blanks_every_frame_of_the_site_and_keeps_the_pages_around_them():
    async with site_and_browser() as (port, endpoint, browser):
        around = f"http://localhost:{port}/around"
        # "nested" is two frames: another site's, with the site's inside it.
        mixed = await open_page(browser, f"{around}?account&to-blob&to-blank&sandboxed&failed&nested", 7)
        many = await open_page(browser, f"{around}?" + "&".join(["account"] * 70), 70)
        strict = await open_page(browser, f"http://localhost:{port}/strict", 1)
        assert len(await site_frames(browser, mixed)) == 6
        held = [await evaluate(browser, frame.target, READ_MARK) for frame in await site_frames(browser, mixed) if frame.storage_key]
        assert held == ["yes"] * 4
        # Last: Chrome runs all of a site's frames in one process, so this one hangs those above with it.
        hangs = await open_page(browser, f"{around}?hangs", 1)

        await browser_site_clear.clear(endpoint, f"http://127.0.0.1:{port}")

        for page in (mixed, many, strict, hangs):
            assert await site_frames(browser, page) == []
            assert await typed(browser, page) == "half typed"
        await asyncio.sleep(2)  # Chrome ends the hung process just after; a frame of the site opened before then hangs in it
        later = await open_page(browser, f"http://localhost:{port}/later", 1)
        assert [await evaluate(browser, row["targetId"], READ_MARK) for row in await frames_in(browser, later)] == ["null"]


@pytest.mark.integration
@pytest.mark.asyncio
async def test_back_in_a_page_that_stayed_open_brings_its_frame_back_signed_out():
    async with site_and_browser() as (port, endpoint, browser):
        page = await open_page(browser, f"http://localhost:{port}/later", 1)
        [frame] = await site_frames(browser, page)
        await evaluate(browser, frame.target, "localStorage.setItem('mark', 'yes'); window.mark = 'yes'")
        await browser_site_clear.clear(endpoint, f"http://127.0.0.1:{port}")
        assert await site_frames(browser, page) == []
        await evaluate(browser, page, "history.back()")
        for _ in range(50):
            await asyncio.sleep(0.1)
            if back := await site_frames(browser, page):
                break
        assert [await evaluate(browser, frame.target, READ_MARK) for frame in back] == ["null"]
        assert await typed(browser, page) == "half typed"


@pytest.mark.integration
@pytest.mark.asyncio
async def test_a_frame_that_asks_before_it_is_left_goes_blank_and_its_page_stays():
    async with site_and_browser() as (port, endpoint, browser):
        page = await open_page(browser, f"http://localhost:{port}/around?asks", 1)
        [frame] = await site_frames(browser, page)
        # Chrome lets a frame ask only once someone has used it.
        await browser.call_in(frame.session, "Runtime.evaluate", expression="1", userGesture=True)
        assert await evaluate(browser, frame.target, "navigator.userActivation.hasBeenActive") is True
        await browser_site_clear.clear(endpoint, f"http://127.0.0.1:{port}")
        assert await site_frames(browser, page) == []
        assert await typed(browser, page) == "half typed"


@pytest.mark.integration
@pytest.mark.asyncio
async def test_a_page_that_keeps_putting_the_frame_back_closes_and_the_other_pages_stay():
    async with site_and_browser() as (port, endpoint, browser):
        again = await open_page(browser, f"http://localhost:{port}/around?again", 1)
        other = await open_page(browser, f"http://localhost:{port}/around?account", 1)
        await browser_site_clear.clear(endpoint, f"http://127.0.0.1:{port}")
        assert again not in [row["targetId"] for row in await targets(browser, "page")]
        assert await typed(browser, other) == "half typed"
        assert not [row for row in await targets(browser, "iframe") if "127.0.0.1" in row["url"]]


@pytest.mark.integration
@pytest.mark.asyncio
async def test_chromes_words_for_a_frame_with_no_saved_data():
    """browser_site_frames compares Chrome's exact text; a Chrome that words it differently fails here first."""
    async with site_and_browser() as (port, _endpoint, browser):
        page = await open_page(browser, f"http://localhost:{port}/around?sandboxed&failed", 2)
        for row in await frames_in(browser, page):
            session = (await browser.call("Target.attachToTarget", targetId=row["targetId"], flatten=True))["sessionId"]
            with pytest.raises(CdpCallError) as refused:
                await browser.call_in(session, "Storage.getStorageKeyForFrame", frameId=row["targetId"])
            assert refused.value.reason == browser_site_frames.NO_STORAGE, row["url"]


@pytest.mark.integration
@pytest.mark.asyncio
async def test_a_blank_page_the_site_opened_closes():
    """It has the site's saved data, and no address that says so."""
    async with site_and_browser() as (port, endpoint, browser):
        site = f"http://127.0.0.1:{port}"
        opener = (await browser.call("Target.createTarget", url=f"{site}/account?in"))["targetId"]
        await until(lambda: evaluate(browser, opener, READ_MARK), "yes")
        before = {row["targetId"] for row in await targets(browser, "page")}
        session = (await browser.call("Target.attachToTarget", targetId=opener, flatten=True))["sessionId"]
        await browser.call_in(session, "Runtime.evaluate", expression="void open('about:blank')", userGesture=True)
        [popup] = [row for row in await targets(browser, "page") if row["targetId"] not in before]
        assert popup["url"] in ("", "about:blank")
        assert await evaluate(browser, popup["targetId"], READ_MARK) == "yes"
        await browser_site_clear.clear(endpoint, site)
        assert not {opener, popup["targetId"]} & {row["targetId"] for row in await targets(browser, "page")}


@pytest.mark.integration
@pytest.mark.asyncio
async def test_what_a_frames_host_saved_in_its_own_page_is_deleted():
    """The host has no cookie and isn't the one the clear was asked for; only its frame names it."""
    async with site_and_browser() as (port, endpoint, browser):
        second = f"http://second.site.localhost:{port}"
        own = (await browser.call("Target.createTarget", url=f"{second}/account?in"))["targetId"]
        await until(lambda: evaluate(browser, own, READ_MARK), "yes")
        await browser.call("Target.closeTarget", targetId=own)
        page = await open_page(browser, f"http://localhost:{port}/second", 1)
        await browser_site_clear.clear(endpoint, f"http://site.localhost:{port}")
        assert await typed(browser, page) == "half typed"
        again = (await browser.call("Target.createTarget", url=f"{second}/account"))["targetId"]
        await until(lambda: evaluate(browser, again, "location.pathname + document.readyState"), "/accountcomplete")
        assert await evaluate(browser, again, READ_MARK) == "null"
