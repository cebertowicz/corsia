"""Real Chrome: a site clear closes the pages that hold one of the site's frames and keeps the others open.

The site is 127.0.0.1 and the pages around its frames are on localhost, which Chrome treats as another site. A "mark"
stands in for a sign-in: the site saves it, and each of its documents copies it to memory as it loads.
"""
import asyncio
import contextlib
import os
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from uuid import uuid4

import pytest

from host_access import browser_cdp, browser_session_commands, browser_site_clear
from host_access.browser_session_state import CdpCallError
from host_access.browser_sessions import BrowserSessionOwner

SITE_FRAMES = {
    "/account": "",
    "/asks": "addEventListener('beforeunload', event => { event.preventDefault(); event.returnValue = 'stay' })",
    "/to-blob": "location = URL.createObjectURL(new Blob(['<script>mark = localStorage.getItem(\"mark\")</' + 'script>'], {type: 'text/html'}))",
    "/to-blank": "setTimeout(() => { location = 'about:blank' }, 100)",
}
# Pages that are busy for a while, then save and ask for "/cookie". The ones with a worker do so in it, over and over.
for name, busy_ms in (("busy-leaving", 2000), ("quick-leaving", 50), ("slower-leaving", 200)):
    SITE_FRAMES[f"/{name}"] = (
        f"addEventListener('pagehide', () => {{ const start = Date.now(); while (Date.now() - start < {busy_ms}) {{}} "
        "localStorage.setItem('leaving', 'yes'); fetch('/cookie?' + Date.now(), {keepalive: true}) })")
SITE_FRAMES["/busy-worker"] = "new Worker('/worker.js')"
SITE_FRAMES["/busy-service-worker"] = (
    "navigator.serviceWorker.register('/service.js').then(() => navigator.serviceWorker.ready)"
    ".then(found => found.active.postMessage('start'))")
SITE_FRAMES["/saving-worker"] = "new Worker('/saving.js')"
SITE_FRAMES["/saving-nested-worker"] = "new Worker('/starts-saving.js')"
SITE_FRAMES["/saving-shared-worker"] = "new SharedWorker('/saving.js')"
SITE_FRAMES["/own-close-worker"] = "new Worker('/own-close.js')"
SITE_FRAMES["/own-close-shared-worker"] = "new SharedWorker('/own-close.js')"
SITE_FRAMES["/stream-close-worker"] = "new Worker('/stream-close.js')"
SITE_FRAMES["/stream-close-shared-worker"] = "new SharedWorker('/stream-close.js')"
SCRIPTS = {
    "/own-close.js": "function close() {} setInterval(() => {}, 50)",  # its close() takes the place of Chrome's
    # Another of Chrome's own functions named close, which Chrome describes in the same words.
    "/stream-close.js": "self.close = WritableStream.prototype.close; setInterval(() => {}, 50)",
    "/worker.js": "setInterval(() => { const start = Date.now(); while (Date.now() - start < 2000) {} "
                  "fetch('/cookie?' + Date.now()) }, 5)",
    "/saving.js": "setInterval(() => { const start = Date.now(); while (Date.now() - start < 700) {} "
                  "fetch('/cookie?' + Date.now()) }, 5)",
    "/starts-saving.js": "new Worker('/saving.js'); setInterval(() => {}, 50)",
    "/service.js": "oninstall = () => skipWaiting(); onactivate = event => event.waitUntil(clients.claim()); "
                   "onmessage = event => { setInterval(() => { const start = Date.now(); while (Date.now() - start < 2000) {} "
                   "fetch('/cookie?' + Date.now()) }, 5); event.waitUntil(new Promise(done => setTimeout(done, 20000))) }",
    "/ticks.js": "let ticks = 0; setInterval(() => postMessage(++ticks), 20)",
    "/shared-ticks.js": "let ticks = 0; onconnect = event => setInterval(() => event.ports[0].postMessage(++ticks), 20)",
}
READ_MARK = "(() => { let saved = null; try { saved = localStorage.getItem('mark') } catch {} return String(window.mark || saved) })()"


COOKIES_ASKED: list[int] = []  # when a script of the site asked for "/cookie", by its own clock, in ms


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        port = self.server.server_port
        path, _, query = self.path.partition("?")
        if path in SCRIPTS or path == "/cookie":
            self.send_response(200)
            self.send_header("Content-Type", "text/javascript")
            if path == "/cookie":
                COOKIES_ASKED.append(int(query))
                self.send_header("Set-Cookie", "asked=yes; Path=/; SameSite=None; Secure")
            self.end_headers()
            self.wfile.write(SCRIPTS.get(path, "").encode())
            return
        site = f"http://127.0.0.1:{port}"
        if path in SITE_FRAMES:
            save = "localStorage.setItem('mark', 'yes');" if query.startswith("in") else ""
            body = f"<body style='margin:0;height:300px'><script>{save} mark = localStorage.getItem('mark'); {SITE_FRAMES[path]}</script>"
        elif path == "/middle":
            body = f"<iframe src='{site}/account?in'></iframe>"
        elif path == "/around":  # /around?account&asks: one frame of the site for each name
            body = "<input id=typed>" + "".join({
                "sandboxed": f"<iframe sandbox='allow-scripts' src='{site}/account'></iframe>",
                "failed": "<iframe src='http://127.0.0.1:1/'></iframe>",
                "elsewhere": f"<iframe src='http://other.localhost:{port}/'></iframe>",
                "nested": f"<iframe src='http://other.localhost:{port}/middle'></iframe>",
            }.get(name, f"<iframe style='border:0' src='{site}/{name}?in'></iframe>") for name in query.split("&"))
        elif path == "/second":
            save = "?in" if query == "in" else ""
            body = f"<input id=typed><iframe src='http://second.site.localhost:{port}/account{save}'></iframe>"
        elif path == "/ticking":  # a page of another site whose script and workers keep running
            body = ("<script>ticks = worked = shared = 0; setInterval(() => ticks++, 20); "
                    "new Worker('/ticks.js').onmessage = event => { worked = event.data }; "
                    "new SharedWorker('/shared-ticks.js').port.onmessage = event => { shared = event.data }</script>")
        elif path == "/later":
            body = f"<input id=typed><iframe src='{site}/account'></iframe>"  # does not sign itself in
        else:
            body = ""
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write(f"<!doctype html><title>{path}</title>{body}".encode())

    def log_message(self, *_args):
        pass


@contextlib.asynccontextmanager
async def running_browser():
    """The endpoint of a browser the product launched, with its own settings, and `attached`: a wait for agent-browser
    to finish attaching to every tab opened so far. Given a command, `attached` runs that one as the agent.

    Await it before anything here closes a tab, a clear included. Chrome drops the reply to a command still pending on
    a tab that closes, and agent-browser then answers nothing for about 30 s (#3776), longer than `close_thread` waits.
    It answers an agent's command only once it has attached, so any harmless one is the wait."""
    name = f"site-clear-frames-{uuid4().hex}"
    owner = BrowserSessionOwner(namespace="corsia-site-clear-frames", instance_key=uuid4().hex)
    try:
        await owner.run(name, ("open", "about:blank"), session="new")
        yield (await browser_session_commands.browser_endpoint(owner, name),
               lambda *command: owner.run(name, command or ("get", "url"), session="existing"))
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
        async with running_browser() as (endpoint, attached), browser_cdp.CdpClient(endpoint) as browser:
            # A Chrome that has just started can take longer over its first delete than the clear waits for one call.
            first = await attach(browser, (await targets(browser, "page"))[0]["targetId"])
            await browser.call_in(first, "Storage.clearDataForOrigin", origin="http://unused.localhost", storageTypes="all")
            yield server.server_port, endpoint, browser, attached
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


# Seconds before a wait gives up, so a state that never comes fails its test instead of hanging the job. It says nothing of
# how fast Chrome should be: a passing test goes on as soon as the state is there. The one known to have run out at 5 s, in
# the macOS job, waits for Chrome's session file: 2.0 to 2.2 s in ten runs on another Mac; how long the job needed isn't
# known. 30 is what test_browser_stored_sites_real gives Chrome in that job.
HANG_GUARD = 30


async def until(read, expected):
    gives_up = time.monotonic() + HANG_GUARD
    while (value := await read()) != expected:
        if time.monotonic() > gives_up:
            raise AssertionError(f"still {value!r}, not {expected!r}, after {HANG_GUARD} s")
        await asyncio.sleep(0.1)


async def frames_in(browser, page):
    """The page's frames that run in a process of their own, nested ones included."""
    inside, rows = {page}, await targets(browser, "iframe")
    for _ in rows:
        inside |= {row["targetId"] for row in rows if row.get("parentId") in inside}
    return [row["targetId"] for row in rows if row["targetId"] in inside]


async def open_alone(browser, url):
    """Open a page and wait for it to load. The blank page that Chrome shows first says "complete" too."""
    page = (await browser.call("Target.createTarget", url=url))["targetId"]
    await until(lambda: evaluate(browser, page, "document.readyState + ' ' + location.href"), f"complete {url}")
    return page


async def open_page(browser, url, frames):
    """Open the page, wait for its frames, and type into it."""
    page = (await browser.call("Target.createTarget", url=url))["targetId"]
    for _ in range(100):
        await asyncio.sleep(0.1)
        if len(await frames_in(browser, page)) == frames and await evaluate(browser, page, "document.readyState") == "complete":
            break
    else:
        raise AssertionError(f"{url} did not load {frames} frames: {await targets(browser, 'iframe')}")
    await asyncio.sleep(0.6)  # past the frames' own moves: to a blob: or about:blank address
    await evaluate(browser, page, "document.getElementById('typed').value = 'half typed'")
    return page


async def open_pages(browser):
    return {row["targetId"] for row in await targets(browser, "page")}


async def typed(browser, page):
    assert page in await open_pages(browser), "the page closed"
    return await evaluate(browser, page, "document.getElementById('typed').value")


async def attach(browser, target):
    return (await browser.call("Target.attachToTarget", targetId=target, flatten=True))["sessionId"]


@pytest.mark.integration
@pytest.mark.asyncio
async def test_a_clear_closes_every_page_with_a_frame_of_the_site_and_keeps_the_others():
    async with site_and_browser() as (port, endpoint, browser, attached):
        around = f"http://localhost:{port}/around"
        # One page for each kind of frame, so each is found by itself. "nested" is two frames: another site's, with
        # the site's inside it.
        kinds = {"account": 1, "to-blob": 1, "to-blank": 1, "sandboxed": 1, "nested": 2}
        closing = {kind: await open_page(browser, f"{around}?{kind}", frames) for kind, frames in kinds.items()}
        closing["many"] = await open_page(browser, f"{around}?" + "&".join(["account"] * 70), 70)
        for kind in ("account", "to-blob", "to-blank", "nested"):
            assert "yes" in [await evaluate(browser, frame, READ_MARK) for frame in await frames_in(browser, closing[kind])], kind
        unrelated = await open_page(browser, f"{around}?elsewhere", 1)
        await attached()

        await browser_site_clear.clear(endpoint, f"http://127.0.0.1:{port}")

        still_open = await open_pages(browser)
        assert [kind for kind, page in closing.items() if page in still_open] == []
        assert await typed(browser, unrelated) == "half typed"
        later = await open_page(browser, f"http://localhost:{port}/later", 1)
        assert [await evaluate(browser, frame, READ_MARK) for frame in await frames_in(browser, later)] == ["null"]


@pytest.mark.integration
@pytest.mark.asyncio
async def test_a_frame_of_the_site_that_never_answers_fails_the_clear():
    async with site_and_browser() as (port, endpoint, browser, attached):
        [hangs] = await frames_in(browser, await open_page(browser, f"http://localhost:{port}/around?account", 1))
        await attached()
        with pytest.raises(asyncio.TimeoutError):
            await evaluate(browser, hangs, "for (;;) {}")
        with pytest.raises(asyncio.TimeoutError):  # and it stays hung: no answer in the time every live frame here gets
            await evaluate(browser, hangs, "1")
        with pytest.raises(TimeoutError):
            await browser_site_clear.clear(endpoint, f"http://127.0.0.1:{port}")


def note_deletes(monkeypatch):
    """When each of the clear's deletes started, in ms."""
    deletes, call_in = [], browser_cdp.CdpClient.call_in

    async def noting(self, session, method, **params):
        if method == "Network.enable":  # The scripts have ended. How fast Chrome deletes is not what this tests.
            monkeypatch.setattr(browser_cdp, "BROWSER_CALL_TIMEOUT", 30)
        if method in ("Network.deleteCookies", "Storage.clearDataForOrigin"):
            deletes.append(time.time() * 1000)
        return await call_in(self, session, method, **params)
    monkeypatch.setattr(browser_cdp.CdpClient, "call_in", noting)
    return deletes


@pytest.mark.integration
@pytest.mark.asyncio
@pytest.mark.parametrize("where", ["page", "frame"])
@pytest.mark.parametrize("busy", ["busy-leaving", "busy-worker", "busy-service-worker"])
async def test_a_clear_stops_the_sites_scripts_and_no_other(where, busy, monkeypatch):
    async with site_and_browser() as (port, endpoint, browser, attached):
        site = f"http://127.0.0.1:{port}"
        # Chrome keeps the site's process ready after this page, as it does for a person who used the site just before.
        before = await open_alone(browser, f"{site}/account")
        ticking = (await browser.call("Target.createTarget", url=f"http://localhost:{port}/ticking"))["targetId"]
        if where == "page":
            page = await open_alone(browser, f"{site}/{busy}?in")
        else:
            page = await open_page(browser, f"http://localhost:{port}/around?{busy}", 1)
        await attached()
        await browser.call("Target.closeTarget", targetId=before)
        await asyncio.sleep(1)  # the worker is inside one of its busy spells
        deletes = note_deletes(monkeypatch)

        await browser_site_clear.clear(endpoint, site)

        assert page not in await open_pages(browser)
        seen = await evaluate(browser, ticking, "[ticks, worked, shared]")
        await asyncio.sleep(2.5)  # longer than the page or the worker is busy
        # The site's scripts have ended before the first delete, however long Chrome's deletes take. A request sent
        # just before can still arrive after it, so what counts is when the script ran.
        assert [asked for asked in COOKIES_ASKED if asked > deletes[0]] == []
        now = await evaluate(browser, ticking, "[ticks, worked, shared]")
        assert all(later > earlier > 0 for later, earlier in zip(now, seen, strict=True)), (seen, now)
        cookies = (await browser.call("Storage.getCookies"))["cookies"]
        assert [row["name"] for row in cookies if row["domain"] == "127.0.0.1"] == []
        if where == "page":
            later = await open_alone(browser, f"{site}/account")
        else:
            [later] = await frames_in(browser, await open_page(browser, f"http://localhost:{port}/later", 1))
        assert await evaluate(browser, later, "[localStorage.getItem('mark'), localStorage.getItem('leaving')]") == [None, None]


@pytest.mark.integration
@pytest.mark.asyncio
@pytest.mark.parametrize(("kind", "closer"), [
    ("quick-leaving", "browser"), ("slower-leaving", "browser"), ("slower-leaving", "page"),
    ("saving-worker", "page"), ("saving-nested-worker", "page"), ("saving-shared-worker", "page"),
])
async def test_a_page_that_has_gone_counts_as_closed_in_chrome(kind, closer, monkeypatch):
    async with site_and_browser() as (port, endpoint, browser, attached):
        site = f"http://127.0.0.1:{port}"
        before = await open_alone(browser, f"{site}/account")  # keeps the site's process ready, as above
        await open_page(browser, f"http://localhost:{port}/around?elsewhere", 1)
        page = await open_alone(browser, f"{site}/{kind}?in")
        await attached()
        await browser.call("Target.closeTarget", targetId=before)
        await asyncio.sleep(1)  # the worker is inside one of its busy spells
        session = await attach(browser, page)
        deletes = note_deletes(monkeypatch)
        if closer == "page":
            await browser.call_in(session, "Runtime.evaluate", expression="void setTimeout(() => window.close(), 0)")
        else:
            await browser.call("Target.closeTarget", targetId=page)

        await browser_site_clear.clear(endpoint, site)

        assert page not in await open_pages(browser)
        await asyncio.sleep(1.5)  # longer than the page or the worker is busy
        assert [asked for asked in COOKIES_ASKED if asked > deletes[0]] == []
        cookies = (await browser.call("Storage.getCookies"))["cookies"]
        assert [row["name"] for row in cookies if row["domain"] == "127.0.0.1"] == []
        later = await open_alone(browser, f"{site}/account")
        assert await evaluate(browser, later, "[localStorage.getItem('mark'), localStorage.getItem('leaving')]") == [None, None]


@pytest.mark.integration
@pytest.mark.asyncio
@pytest.mark.parametrize("where", ["page", "frame"])
@pytest.mark.parametrize("kind", ["own-close-worker", "own-close-shared-worker",
                                  "stream-close-worker", "stream-close-shared-worker"])
async def test_a_worker_the_clear_cannot_end_fails_it(where, kind):
    async with site_and_browser() as (port, endpoint, browser, attached):
        site = f"http://127.0.0.1:{port}"
        if where == "page":
            await open_alone(browser, f"{site}/{kind}?in")
        else:
            await open_page(browser, f"http://localhost:{port}/around?{kind}", 1)
        await attached()
        await asyncio.sleep(0.5)  # the worker's script has run
        with pytest.raises(RuntimeError, match="a worker of the site could not be ended"):
            await browser_site_clear.clear(endpoint, site)


@pytest.mark.integration
@pytest.mark.asyncio
@pytest.mark.parametrize("where", ["page", "frame"])
async def test_the_site_asking_before_it_is_left_does_not_hold_up_the_clear(where):
    async with site_and_browser() as (port, endpoint, browser, attached):
        site = f"http://127.0.0.1:{port}"
        unrelated = await open_page(browser, f"http://localhost:{port}/around?elsewhere", 1)
        if where == "page":
            page = asking = (await browser.call("Target.createTarget", url=f"{site}/asks?in"))["targetId"]
            await until(lambda: evaluate(browser, page, READ_MARK), "yes")
        else:
            page = await open_page(browser, f"http://localhost:{port}/around?asks", 1)
            [asking] = await frames_in(browser, page)
        # Chrome lets a page ask only once someone has used it.
        await browser.call_in(await attach(browser, asking), "Runtime.evaluate", expression="1", userGesture=True)
        assert await evaluate(browser, asking, "navigator.userActivation.hasBeenActive") is True
        await attached()
        await browser_site_clear.clear(endpoint, site)
        assert page not in await open_pages(browser)
        assert await typed(browser, unrelated) == "half typed"


@pytest.mark.integration
@pytest.mark.asyncio
async def test_chromes_words_for_no_saved_data_and_for_one_that_went_away():
    """browser_site_clear compares Chrome's exact text; a Chrome that words it differently fails here first."""
    async with site_and_browser() as (port, _endpoint, browser, attached):
        async def words(session, method, **params):
            with pytest.raises(CdpCallError) as refused:
                await asyncio.wait_for(browser.call_in(session, method, **params), 5)
            return refused.value.reason

        page = await open_page(browser, f"http://localhost:{port}/around?sandboxed&failed", 2)
        for frame in await frames_in(browser, page):
            session = await attach(browser, frame)
            assert await words(session, "Storage.getStorageKeyForFrame", frameId=frame) == browser_site_clear.NO_STORAGE
        await attached()
        await browser.call("Target.closeTarget", targetId=page)
        await until(lambda: frames_in(browser, page), [])
        staying = await attach(browser, (await targets(browser, "page"))[0]["targetId"])
        assert (await words(None, "Target.attachToTarget", targetId=frame, flatten=True),
                await words(session, "Storage.getStorageKeyForFrame", frameId=frame),
                await words(staying, "Storage.getStorageKeyForFrame", frameId=frame)) == browser_site_clear.GONE


@pytest.mark.integration
@pytest.mark.asyncio
async def test_a_blank_page_the_site_opened_closes():
    """It has the site's saved data, and no address that says so."""
    async with site_and_browser() as (port, endpoint, browser, attached):
        site = f"http://127.0.0.1:{port}"
        opener = (await browser.call("Target.createTarget", url=f"{site}/account?in"))["targetId"]
        await until(lambda: evaluate(browser, opener, READ_MARK), "yes")
        before = {row["targetId"] for row in await targets(browser, "page")}
        session = (await browser.call("Target.attachToTarget", targetId=opener, flatten=True))["sessionId"]
        await browser.call_in(session, "Runtime.evaluate", expression="void open('about:blank')", userGesture=True)
        [popup] = [row for row in await targets(browser, "page") if row["targetId"] not in before]
        assert popup["url"] in ("", "about:blank")
        assert await evaluate(browser, popup["targetId"], READ_MARK) == "yes"
        await attached()
        await browser_site_clear.clear(endpoint, site)
        assert not {opener, popup["targetId"]} & await open_pages(browser)


@pytest.mark.integration
@pytest.mark.asyncio
async def test_what_a_frames_host_saved_in_its_own_page_is_deleted():
    """The host has no cookie and isn't the one the clear was asked for; only its frame names it."""
    async with site_and_browser() as (port, endpoint, browser, attached):
        second = f"http://second.site.localhost:{port}"
        own = (await browser.call("Target.createTarget", url=f"{second}/account?in"))["targetId"]
        await until(lambda: evaluate(browser, own, READ_MARK), "yes")
        await attached()
        await browser.call("Target.closeTarget", targetId=own)
        page = await open_page(browser, f"http://localhost:{port}/second", 1)
        await attached()
        await browser_site_clear.clear(endpoint, f"http://site.localhost:{port}")
        assert page not in await open_pages(browser)
        again = (await browser.call("Target.createTarget", url=f"{second}/account"))["targetId"]
        await until(lambda: evaluate(browser, again, "location.pathname + document.readyState"), "/accountcomplete")
        assert await evaluate(browser, again, READ_MARK) == "null"
