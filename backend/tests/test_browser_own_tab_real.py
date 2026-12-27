"""Real Chrome: a session's page is the tab agent-browser acts on, whichever tab is in front and whatever address they share.

Every load of the page carries its own number, so the page the resolver names can be compared with the one agent-browser reads.
"""
import asyncio
from contextlib import contextmanager
from functools import partial
from http.server import BaseHTTPRequestHandler
import itertools
import json
import os
import re
from socketserver import ThreadingTCPServer
from threading import Thread

import pytest

from host_access import browser_cdp, browser_cdp_targets, browser_session_commands
from tests.test_browser_native import native_owner  # noqa: F401 - fixture

pytestmark = [pytest.mark.integration, pytest.mark.skipif(
    os.environ.get("CORSIA_NATIVE_BROWSER_TEST") != "1", reason="explicit native-browser job only",
)]
POPUP = """<button onclick="const w = window.open(''); w.document.open(); w.document.write('<p id=load>load-0.</p>'); w.document.close()">Open</button>"""

NO_CLOCK = "<script>Object.defineProperty(window, 'performance', {value: {}})</script>"


@contextmanager
def _site():
    loads = itertools.count(1)

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802 - BaseHTTPRequestHandler protocol name
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            clock = NO_CLOCK if "no-clock" in self.path else ""
            self.wfile.write(f"<!doctype html><title>Same</title>{clock}<p id=load>load-{next(loads)}.</p>{POPUP}".encode())

        def log_message(self, *_args):
            pass

    # Not HTTPServer: it looks up the machine's name when it binds, which can take half a minute on a macOS runner.
    server = ThreadingTCPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()


async def _number(endpoint):
    async with browser_cdp.CdpClient(endpoint) as cdp:
        said = await cdp.call("Runtime.evaluate", expression="document.getElementById('load')?.textContent", returnByValue=True)
    return said["result"].get("value")


async def _keep_moving(endpoint):
    # From here, not by a timer in the page: Chrome slows the timers of a tab that is not in front.
    async with browser_cdp.CdpClient(endpoint) as cdp:
        for step in itertools.count():
            await cdp.call("Runtime.evaluate", expression=f"history.replaceState(null, '', '/page?{step}')")


async def _throw(endpoint, text):
    thrower = f"Object.defineProperty(window, 'performance', {{get() {{ throw {json.dumps(text)} }}}}); 1"
    async with browser_cdp.CdpClient(endpoint) as cdp:
        assert "exceptionDetails" not in await cdp.call("Runtime.evaluate", expression=thrower)


@pytest.mark.parametrize("case", ["same address", "address moves", "address with a name", "written popup", "no clock",
                                  "other tab never answers", "other tab throws the answer"])
async def test_the_sessions_page_is_the_tab_agent_browser_acts_on(native_owner, case):  # noqa: F811
    thread = "native-own-tab"
    with _site() as site:
        run = partial(native_owner.run, thread, session="existing", notice=False)
        # Chrome lists the name in such an address and agent-browser leaves it out.
        first = site.replace("//", "//someone@") if case == "address with a name" else site
        mark = "no-clock" if case == "no clock" else ""
        assert not (await native_owner.run(thread, ["open", f"{first}/page?{mark}"])).startswith("Error:")
        if case == "written popup":  # it takes its opener's address, while Chrome lists it as blank; agent-browser moves to it
            assert not (await run(["click", "button"])).startswith("Error:")
        else:
            assert not (await run(["tab", "new", f"{site}/{'other' if mark else 'page'}?{mark}"])).startswith("Error:")
            assert not (await run(["tab", "t1"])).startswith("Error:")
        own = re.search(r"load-\d+\.", await run(["get", "text", "#load"]))[0]
        # Put the other tab in front, as a click on a tab does, and wait until Chrome's list shows it there.
        runtime = await native_owner._admit(thread, lease_id=None, show_window=None, session="existing")
        command = partial(browser_session_commands._command, native_owner, runtime, None)
        browser = await browser_cdp.browser_endpoint(command, "no browser")
        numbers = {page["webSocketDebuggerUrl"]: await _number(page["webSocketDebuggerUrl"])
                   for page in browser_cdp_targets.page_targets(browser) if page["url"].startswith((site, first, "about:blank"))}
        [other] = [endpoint for endpoint, number in numbers.items() if number != own]
        async with browser_cdp.CdpClient(browser) as cdp:
            await cdp.call("Target.activateTarget", targetId=other.rsplit("/", 1)[-1])
        async with asyncio.timeout(10):
            while browser_cdp_targets.page_targets(browser)[0]["webSocketDebuggerUrl"] != other:
                await asyncio.sleep(0.05)
        if case == "other tab never answers":
            async with browser_cdp.CdpClient(other) as cdp:
                await cdp.call("Runtime.evaluate", expression="setTimeout(() => { for (;;); }, 0); 1")
        [mine] = [endpoint for endpoint, number in numbers.items() if number == own]
        moving = asyncio.create_task(_keep_moving(mine)) if case == "address moves" else None
        if case == "other tab throws the answer":
            async with browser_cdp.CdpClient(mine) as cdp:
                said = (await cdp.call("Runtime.evaluate", expression=browser_cdp_targets.WHICH_DOCUMENT))["result"]["value"]
            await _throw(other, said)
        for _ in range(5):
            assert numbers[await native_owner.page_endpoint(thread)] == own
        # A read goes through the page check, which looks at the page the resolver names.
        assert own in await asyncio.wait_for(run(["get", "text", "#load"]), 30)
        if case == "other tab throws the answer":  # agent-browser doesn't take what a page throws for its answer either
            await _throw(mine, said)
            assert browser_cdp._data_field(await command(("eval", browser_cdp_targets.WHICH_DOCUMENT), 10), "result") is None
        if moving:
            assert not moving.done(), "the address stopped moving"
            moving.cancel()
