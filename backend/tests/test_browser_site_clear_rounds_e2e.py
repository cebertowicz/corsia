"""Real Chrome: an agent's next command answers after a site clear closes its page, round after round (#3776).

One round is what a grant end does to a live session: the agent's page shows the site, the site is cleared
(its pages are closed under the agent's daemon), and the agent's next command follows. The single-round test in
test_browser_site_clear_e2e.py has stalled on that next command with nothing in its log to say why. This test
repeats the round and records Chrome's own target events while it runs, so a stall prints the order in which
pages were created, attached, detached and closed around it.

The cause: the clear opened a page of its own and closed it again, and when that close landed while the daemon was
still attaching to the page, Chrome dropped the daemon's pending reply and the daemon waited on it for good. The
forced test makes that timing happen every round, so it fails on any clear that still opens and closes a page.
Like the single-round test, these run the daemon with AGENT_BROWSER_DEBUG=1, which the product does not set.
"""
import asyncio
import os
from http.server import ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from uuid import uuid4

import pytest

from host_access import (browser_cdp, browser_environment, browser_session_commands, browser_session_launch,
                         browser_site_clear)
from host_access.browser_sessions import BrowserSessionOwner
from tests import browser_cdp_proxy
from tests.browser_target_timeline import Timeline
from tests.test_browser_site_clear_e2e import Handler, _daemon_log, _debug_environment

# The single-round test stalled in 3 of 6 native CI runs in #3776. Derived, not measured: if one round stalls
# that often, 12 rounds all answer by chance in 1 run in 4,096 (0.5^12), so a pass says the round doesn't stall.
ROUNDS = 12
# With the race forced, a clear that leaves a page closing under the daemon stalls in its first round.
FORCED_ROUNDS = 3

# The daemon ends every ordinary action within its default timeout, which the product sets; a daemon still
# silent one such timeout after a stall is stuck, not slow.
_DAEMON_ACTION_SECONDS = int(browser_environment.client_environment({}, Path("."), None)["AGENT_BROWSER_DEFAULT_TIMEOUT"]) / 1000


async def _register_worker(owner, name):
    async with browser_cdp.CdpClient(await owner.page_endpoint(name)) as page:
        result = await page.call("Runtime.evaluate", expression="(async () => { await navigator.serviceWorker.register('/sw.js'); await navigator.serviceWorker.ready; return location.href; })()", awaitPromise=True, returnByValue=True)
    assert result["result"].get("value", "").startswith("http://127.0.0.1:"), result


@pytest.mark.integration
@pytest.mark.asyncio
async def test_each_command_after_a_site_clear_answers(monkeypatch, tmp_path):
    await _rounds(monkeypatch, tmp_path, ROUNDS, force_race=False)


@pytest.mark.integration
@pytest.mark.asyncio
async def test_a_site_clear_leaves_no_page_closing_under_an_attaching_agent(monkeypatch, tmp_path):
    """#3776's race, forced: the daemon's first command on any page another connection opens is held until that
    connection closes the page or ends. A clear that opens and closes a page of its own then loses that command's
    reply under the daemon every round, so the agent's next command stalls; a clear that leaves no such page doesn't."""
    if browser_session_launch.sys.platform == "darwin":
        pytest.skip("the proxy sits on the daemon's connection only where the daemon launches Chrome (Linux)")
    await _rounds(monkeypatch, tmp_path, FORCED_ROUNDS, force_race=True)


async def _rounds(monkeypatch, tmp_path, rounds, *, force_race):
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
    # The daemon's own CDP connection goes through a recording proxy, so a stall shows its last exchange with Chrome.
    rows = _record_daemon_cdp(monkeypatch, tmp_path, force_race=force_race)
    try:
        await owner.run(name, ("open", site), session="new")
        endpoint = await browser_session_commands.browser_endpoint(owner, name)
        await timeline.record(endpoint)
        for round_number in range(rounds):
            await _register_worker(owner, name)
            current = await _current(owner, name)
            timeline.mark(f"test round {round_number}: daemon page {current}; outside page, clear")
            # As in the single-round test: a page opened from outside the daemon, which the daemon may take as
            # its current page, then the clear at once, with no gap between them.
            async with browser_cdp.CdpClient(endpoint) as browser:
                await browser.call("Target.createTarget", url="about:blank")
            await browser_site_clear.clear(endpoint, site)
            timeline.mark(f"test round {round_number}: open")
            browser_cdp_proxy.mark(rows, f"test round {round_number}: open")
            try:
                await owner.run(name, ("open", site), session="existing")
            except Exception:
                timeline.mark(f"test round {round_number}: open failed")
                browser_cdp_proxy.mark(rows, f"test round {round_number}: open failed")
                await _after_stall(owner, name, timeline)
                print("--- #3776 daemon CDP exchange (last rows; c1 is the daemon's first connection) ---")
                print("\n".join(_lines(rows)[-2000:]))
                raise
            timeline.mark(f"test round {round_number}: open answered, daemon page {await _current(owner, name)}")
    finally:
        timeline.stop()
        print("--- #3776 timeline ---")
        print("\n".join(timeline.rows))
        # Proof the daemon's connection went through the proxy: rows the proxy wrote, beyond the test's own.
        kept = _lines(rows)
        print(f"--- #3776 proxy kept {len(kept)} rows, {sum(' c1 ' in line for line in kept)} on c1; first: {kept[:3]}")
        print("--- #3776 forced holds ---\n" + "\n".join(line for line in kept if " holding " in line or " forwarding " in line))
        await owner.close_thread(name)
        print(f"--- #3776 proxy's last row after the close: {_lines(rows)[-1:]}")
        server.shutdown()
        server.server_close()
        thread.join()


def _record_daemon_cdp(monkeypatch, directory, *, force_race):
    """Where the daemon launches Chrome itself (Linux), give it Chrome behind the recording proxy; the rows file."""
    rows = directory / "daemon-cdp-rows.txt"
    rows.touch()
    if browser_session_launch.sys.platform == "darwin":
        return rows  # The owner launches Chrome and passes the daemon --cdp; this test chases the Linux stall.
    select = browser_session_launch.select_chrome

    async def behind_proxy(owner, agent_browser):
        chrome, source = await select(owner, agent_browser)
        return browser_cdp_proxy.wrapper_script(directory, chrome, rows, force_race=force_race), source

    monkeypatch.setattr(browser_session_launch, "select_chrome", behind_proxy)
    return rows


def _lines(rows):
    return rows.read_text().splitlines()


async def _current(owner, name):
    """The daemon's current page, as the first 8 characters of its target id (the timeline's form)."""
    return (await owner.page_endpoint(name)).rsplit("/", 1)[-1][:8]


async def _after_stall(owner, name, timeline):
    """Whether the daemon answers once given one more action's time: a slow daemon and a stuck one look alike."""
    runtime = owner._sessions.get(name)
    await asyncio.sleep(_DAEMON_ACTION_SECONDS)
    try:
        # browser_endpoint bounds its own cdp-url call (10 s).
        await browser_session_commands.browser_endpoint(owner, name)
        timeline.mark(f"test: cdp-url answered after a further {_DAEMON_ACTION_SECONDS:g} s")
    except Exception as exc:  # diagnostics only: the stall is re-raised by the caller
        timeline.mark(f"test: cdp-url still unanswered after a further {_DAEMON_ACTION_SECONDS:g} s ({type(exc).__name__})")
    session = runtime.record.session if runtime is not None else None
    print(f"--- #3776 daemon log (session {session}) ---\n{_daemon_log(owner.socket_dir, session)}")
