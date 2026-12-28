"""Real Chrome: an agent's next command answers after a site clear closes its page, round after round (#3776).

One round is what a grant end does to a live session: the agent's page shows the site, the site is cleared
(its pages are closed under the agent's daemon), and the agent's next command follows.

The cause of #3776: the clear opened a page of its own and closed it again, and when that close landed while the
daemon was still attaching to the page, Chrome dropped the daemon's pending reply and the daemon waited on it for
good. This test forces that timing every round, so it fails on any clear that opens and closes a page the daemon
attaches to. Chrome's settings page, which the clear opens and closes to read Chrome's list, must not be one.
"""
import asyncio
import os
from http.server import ThreadingHTTPServer
from threading import Thread
from uuid import uuid4

import pytest

from host_access import browser_cdp, browser_chrome_choice, browser_session_commands, browser_session_launch, browser_site_clear
from host_access.browser_sessions import BrowserSessionOwner
from tests import browser_cdp_proxy
from tests.test_browser_site_clear_e2e import Handler

# With the race forced, a clear that leaves a page closing under the daemon stalls in its first round.
FORCED_ROUNDS = 3


class FramingHandler(Handler):
    def do_GET(self):
        if self.path != "/around":
            return super().do_GET()
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write(f"<title>Around</title><iframe src='http://127.0.0.1:{self.server.server_port}/'></iframe>".encode())


async def _open_framed(endpoint, port):
    """Another site's page (localhost) with the site in a frame, which the clear closes like the site's own."""
    async with browser_cdp.CdpClient(endpoint) as browser:
        page = (await browser.call("Target.createTarget", url=f"http://localhost:{port}/around"))["targetId"]
        for _ in range(100):
            rows = (await browser.call("Target.getTargets"))["targetInfos"]
            if [row for row in rows if row["type"] == "iframe" and row.get("parentId") == page and "127.0.0.1" in row["url"]]:
                return page
            await asyncio.sleep(0.1)
    raise AssertionError(f"the site's frame did not load: {rows}")


async def _open_pages(endpoint):
    async with browser_cdp.CdpClient(endpoint) as browser:
        rows = (await browser.call("Target.getTargets"))["targetInfos"]
    return [row["targetId"] for row in rows if row["type"] == "page"]


async def _register_worker(owner, name):
    async with browser_cdp.CdpClient(await owner.page_endpoint(name)) as page:
        result = await page.call("Runtime.evaluate", expression="(async () => { await navigator.serviceWorker.register('/sw.js'); await navigator.serviceWorker.ready; return location.href; })()", awaitPromise=True, returnByValue=True)
    assert result["result"].get("value", "").startswith("http://127.0.0.1:"), result


@pytest.mark.integration
@pytest.mark.asyncio
async def test_a_site_clear_leaves_no_page_closing_under_an_attaching_agent(monkeypatch, tmp_path):
    """#3776's race, forced: the daemon's first command on any page another connection opens is held until that
    connection closes the page or ends. A clear that opens and closes a page of its own then loses that command's
    reply under the daemon every round, so the agent's next command stalls; a clear that leaves no such page doesn't."""
    if os.environ.get("CORSIA_BROWSER_E2E") != "1":
        pytest.skip("requires isolated host browser environment")
    if browser_session_launch.sys.platform == "darwin":
        pytest.skip("the proxy sits on the daemon's connection only where the daemon launches Chrome (Linux)")
    _chrome_behind_proxy(monkeypatch, tmp_path)
    server = ThreadingHTTPServer(("127.0.0.1", 0), FramingHandler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    site = f"http://127.0.0.1:{server.server_port}"
    name = f"site-clear-rounds-{uuid4().hex}"
    owner = BrowserSessionOwner(namespace="corsia-site-clear-rounds", instance_key=uuid4().hex)
    try:
        await owner.run(name, ("open", site), session="new")
        endpoint = await browser_session_commands.browser_endpoint(owner, name)
        for _ in range(FORCED_ROUNDS):
            await _register_worker(owner, name)
            framed = await _open_framed(endpoint, server.server_port)
            # A page opened from outside the daemon, which the daemon may take as its current page, then the clear.
            async with browser_cdp.CdpClient(endpoint) as browser:
                await browser.call("Target.createTarget", url="about:blank")
            # Read before each clear, as the product does on Linux: a grant's end asks the daemon for the browser's address.
            endpoint = await browser_session_commands.browser_endpoint(owner, name)
            assert await browser_site_clear.clear(endpoint, site, ask_chrome=True) is True
            assert framed not in await _open_pages(endpoint)
            await owner.run(name, ("open", site), session="existing")
        report = browser_cdp_proxy.report(tmp_path)
        # A pass counts only if the daemon's own connection (the proxy's first) went through the race-forcing proxy
        # and the proxy itself raised nothing.
        assert "open c1" in report and not [line for line in report if line.startswith("error")], report
    finally:
        await owner.close_thread(name)
        server.shutdown()
        server.server_close()
        thread.join()


def _chrome_behind_proxy(monkeypatch, directory):
    """Give the daemon, which launches Chrome itself on Linux, Chrome behind the race-forcing proxy."""
    select = browser_chrome_choice.select_chrome

    async def behind_proxy(owner, agent_browser):
        chrome, source = await select(owner, agent_browser)
        return browser_cdp_proxy.wrapper_script(directory, chrome), source

    monkeypatch.setattr(browser_chrome_choice, "select_chrome", behind_proxy)
