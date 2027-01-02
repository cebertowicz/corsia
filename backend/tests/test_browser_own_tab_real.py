"""Real Chrome: a session's page is the tab agent-browser acts on, whichever tab is in front and whatever address they share.

Every load of the page carries its own number, so the page the resolver names can be compared with the one agent-browser reads.
"""
import asyncio
from contextlib import contextmanager
from functools import partial
from http.server import BaseHTTPRequestHandler
import itertools
import os
import re
from socketserver import ThreadingTCPServer
from threading import Thread

import pytest

from host_access import browser_cdp, browser_cdp_targets, browser_control, browser_session_commands, browser_tab_script
from host_access.browser_session_state import BrowserSessionError
from tests.test_browser_native import native_owner  # noqa: F401 - fixture

pytestmark = [pytest.mark.integration, pytest.mark.skipif(
    os.environ.get("CORSIA_NATIVE_BROWSER_TEST") != "1", reason="explicit native-browser job only",
)]
POPUP = """<button onclick="const w = window.open(''); w.document.open(); w.document.write('<p id=load>load-0.</p>'); w.document.close()">Open</button>"""

WHO = "[location.href, document.title, performance.timeOrigin]"


@contextmanager
def _site(*headers):
    loads = itertools.count(1)

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802 - BaseHTTPRequestHandler protocol name
            self.send_response(200)
            for name, value in (("Content-Type", "text/html"), *headers):
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(f"<!doctype html><title>Same</title><p id=load>load-{next(loads)}.</p>{POPUP}".encode())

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


async def _evaluate(endpoint, expression):
    async with browser_cdp.CdpClient(endpoint) as cdp:
        said = await cdp.call("Runtime.evaluate", expression=expression, returnByValue=True)
    assert "exceptionDetails" not in said
    return said["result"].get("value")


async def _same_title_and_start_time(endpoint, other):
    """Give both pages the same address, title and start time."""
    address, title, started = await _evaluate(other, WHO)
    await _evaluate(endpoint, f"history.replaceState(null, '', {address!r}); document.title = {title!r};"
                              f" Object.defineProperty(performance, 'timeOrigin', {{value: {started}}}); 1")
    assert await _evaluate(endpoint, WHO) == [address, title, started]


@pytest.mark.parametrize("case", ["same address", "address moves", "address with a name", "written popup",
                                  "other tab never answers", "same title and start time", "its own breakpoints", "password box"])
async def test_the_sessions_page_is_the_tab_agent_browser_acts_on(native_owner, case):  # noqa: F811
    thread = "native-own-tab"
    with _site() as site:
        run = partial(native_owner.run, thread, session="existing", notice=False)
        # Chrome lists the name in such an address and agent-browser leaves it out.
        first = site.replace("//", "//someone@") if case == "address with a name" else site
        assert not (await native_owner.run(thread, ["open", f"{first}/page?"])).startswith("Error:")
        if case == "written popup":  # it takes its opener's address, while Chrome lists it as blank; agent-browser moves to it
            assert not (await run(["click", "button"])).startswith("Error:")
        else:
            assert not (await run(["tab", "new", f"{site}/page?"])).startswith("Error:")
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
        if case == "same title and start time":
            await _same_title_and_start_time(other, mine)
        if case == "its own breakpoints":  # They stop a page only while something listens to its scripts, as the resolver does.
            await _evaluate(mine, "window.passed = 0; setInterval(() => { debugger; passed += 1 }, 20); 1")
        for _ in range(5):
            assert numbers[await native_owner.page_endpoint(thread)] == own
        if case == "password box":  # The page check answers for a page that changed while its tab was behind another.
            await _evaluate(mine, "document.body.innerHTML = '<div><input type=password><button>Sign in</button></div>'; 1")
            probe = await asyncio.wait_for(browser_cdp.page_password_probe(mine, {}), 30)
            assert len(probe.visible_nodes) == 1
            return
        # A read goes through the page check, which looks at the page the resolver names.
        assert own in await asyncio.wait_for(run(["get", "text", "#load"]), 30)
        if case == "its own breakpoints":
            before = await _evaluate(mine, "passed")
            async with asyncio.timeout(10):
                while await _evaluate(mine, "passed") <= before:  # the page still runs
                    await asyncio.sleep(0.05)
        if moving:
            assert not moving.done(), "the address stopped moving"
            moving.cancel()


async def test_a_script_runs_on_the_checked_tab(native_owner, monkeypatch):  # noqa: F811
    thread = "native-checked-tab"
    with _site() as site:
        run = partial(native_owner.run, thread, session="existing", notice=False)
        assert not (await native_owner.run(thread, ["open", f"{site}/page?"])).startswith("Error:")
        runtime = await native_owner._admit(thread, lease_id=None, show_window=None, session="existing")
        command = partial(browser_session_commands._command, native_owner, runtime, None)
        checked = await native_owner.page_endpoint(thread)
        own, check, moved = await _number(checked), browser_control.check_page_access, []

        async def check_then_move(*args, **kwargs):
            access = await check(*args, **kwargs)
            if not moved:
                moved.append((await command(("tab", "new", f"{site}/page?"), 10)).returncode)
            return access

        monkeypatch.setattr(browser_control, "check_page_access", check_then_move)
        assert await asyncio.wait_for(run(["eval", "document.getElementById('load').textContent"]), 30) == own
        assert moved == [0]
        assert await native_owner.page_endpoint(thread) != checked, "agent-browser is still on the tab that was checked"


@pytest.mark.parametrize("when, headers", [
    ("before its document is compared", []),
    ("after its document is compared", []),  # Chrome keeps the old page for Back, and names its script context differently
    ("after its document is compared", [("Cache-Control", "no-store")]),
], ids=["before its document is compared", "after its document is compared", "after it, and Chrome keeps no old page"])
async def test_a_script_never_runs_in_a_document_that_came_after_the_check(native_owner, monkeypatch, when, headers):  # noqa: F811
    thread = "native-checked-document"
    with _site(*headers) as site:
        run = partial(native_owner.run, thread, session="existing", notice=False)
        assert not (await native_owner.run(thread, ["open", f"{site}/page?"])).startswith("Error:")
        checked = await native_owner.page_endpoint(thread)
        own, moved = await _number(checked), []

        async def move():
            async with browser_cdp.CdpClient(checked) as cdp:
                await cdp.call("Page.navigate", url=f"{site}/page?next")
            async with asyncio.timeout(10):
                while await _number(checked) in (None, own):
                    await asyncio.sleep(0.05)
            moved.append(True)

        where, name = ((browser_control, "check_page_access") if when.startswith("before") else (browser_tab_script, "_context"))
        before = getattr(where, name)

        async def then_move(*args, **kwargs):
            found = await before(*args, **kwargs)
            if not moved:
                await move()
            return found

        monkeypatch.setattr(where, name, then_move)
        script = ["eval", "document.title = 'ran'; document.getElementById('load').textContent"]
        with pytest.raises(BrowserSessionError) as refused:
            await asyncio.wait_for(run(script), 30)
        assert (moved, refused.value.may_have_run) == ([True], False)
        assert await _evaluate(checked, "document.title") == "Same", "the script ran in the document that came after"
        assert await asyncio.wait_for(run(script), 30) not in (own, ""), "the next script reads the page that shows now"
