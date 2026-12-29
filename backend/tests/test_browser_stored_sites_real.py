"""Real Chrome: a site clear reads Chrome's own list of what it holds for the site and deletes that.

These clears are given no recorded storage keys, so what is deleted of the site's frames is what that list gave. It is on
a page of Chrome's own, which any version can change: the clear then reports "partly_watched", and these tests fail.

Chrome is started as in test_browser_page_reports_real, and the pages are those of test_browser_site_clear_frames_e2e: the
site is 127.0.0.1, and other.localhost is another site.
"""
from __future__ import annotations

import asyncio
from contextlib import contextmanager
import json
import os
from pathlib import Path
from socketserver import ThreadingTCPServer
from threading import Event, Thread
from types import SimpleNamespace
from urllib.parse import urlsplit
from urllib.request import urlopen

import pytest

from host_access import browser_cdp, browser_grant_cleanup as cleanup, browser_grant_records as records
from host_access import browser_pane, browser_screencast, browser_session_commands, browser_site_clear, browser_stored_sites
from host_access.browser_cdp_targets import SETTINGS_PAGE, page_targets
from tests.test_browser_grant_cleanup import outcomes, owner, reset_records, runtime  # noqa: F401 - fixture
from tests.test_browser_page_reports_real import MAC_JOB, NATIVE_JOB, _chrome
from tests.test_browser_site_clear_frames_e2e import Handler, READ_MARK, evaluate, frames_in, open_page, open_pages, running_browser, targets, until

pytestmark = [pytest.mark.integration, pytest.mark.skipif(
    not (NATIVE_JOB or MAC_JOB), reason="native browser job, or the macOS integration job with Chrome installed",
)]
SAVE = "localStorage.setItem('mark', 'yes')"
SAVE_DATABASE = """new Promise((done, failed) => { const asked = indexedDB.open('mark', 1); asked.onerror = failed;
    asked.onsuccess = () => { asked.result.close(); done('yes') } })"""
NEVER = "new Promise(() => {})"
# Seconds a browser call may take in the cases about what Chrome's list gives. A machine of the macOS job once took longer
# than a clear waits, by how much isn't known. What bounds the number is that job's time: it may take 35 minutes, takes
# about 21, and stops at its first failure, so a passing run waits this long once and a page that never answers adds one
# more. The native browser job has no such room and keeps the product's limit.
# What a clear does when Chrome takes too long is in test_browser_stored_sites.
ANSWER_LIMIT = 30 if MAC_JOB else browser_cdp.BROWSER_CALL_TIMEOUT
READ_DATABASE = "indexedDB.databases().then(all => all.length ? 'yes' : 'null')"


@pytest.fixture
def time_to_answer(monkeypatch):
    """For a case about what Chrome's list gives, not how fast: every browser call of its clears may take ANSWER_LIMIT."""
    monkeypatch.setattr(browser_cdp, "BROWSER_CALL_TIMEOUT", ANSWER_LIMIT)


@contextmanager
def _pages():
    # Not HTTPServer: it looks up the machine's name when it binds, which can take half a minute on a macOS runner.
    server = ThreadingTCPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    server.server_port = server.server_address[1]  # type: ignore[attr-defined]  # the handler reads it
    Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield server.server_address[1]
    finally:
        server.shutdown()
        server.server_close()


class Site:
    """The site's frame inside another site's page, or inside its own page with the other site's frame between."""

    def __init__(self, browser, port, own_page):
        self.browser, self.site, self.other = browser, f"http://127.0.0.1:{port}", f"http://other.localhost:{port}"
        self.top = self.site if own_page else f"http://localhost:{port}"
        self.signs_in, self.only_reads = ((f"{self.other}/middle", f"{self.other}/later") if own_page else
                                          (f"{self.site}/account?in", f"{self.site}/account"))

    async def _frame(self, page, address):
        inside = await frames_in(self.browser, page)
        found = [row["targetId"] for row in await targets(self.browser, "iframe")
                 if row["targetId"] in inside and row["url"].startswith(address)]
        return found[0] if found else None

    async def _finds(self, frame, asking):
        if asking is None:
            return await evaluate(self.browser, frame, READ_MARK)
        await evaluate(self.browser, frame, f"void ({asking}).then(found => {{ answer = found }}, () => {{ answer = 'failed' }})")

        async def answered():
            return await evaluate(self.browser, frame, "window.answer !== undefined")
        await until(answered, True)
        return await evaluate(self.browser, frame, "answer")

    async def show(self, address, asking=None):
        """Open the page around the frame at the address; what the site's frame then finds saved, and the other site's.
        With ``asking``, what that script answers in each of the two frames instead."""
        page = await open_page(self.browser, f"{self.top}/around?elsewhere", 1)
        other = await self._frame(page, self.other)
        if address == self.signs_in:
            await evaluate(self.browser, other, SAVE)
        others = await self._finds(other, asking)
        await evaluate(self.browser, page, f"void (document.querySelector('iframe').src = '{address}')")

        async def loaded():
            frame = await self._frame(page, f"{self.site}/account")
            return frame is not None and await evaluate(self.browser, frame, "document.readyState") == "complete"
        await until(loaded, True)
        mine = await self._finds(await self._frame(page, f"{self.site}/account"), asking)
        await self.browser.call("Target.closeTarget", targetId=page)

        async def still_open():
            return page in await open_pages(self.browser)
        await until(still_open, False)
        return mine, others


def _session(profile: Path, chrome):
    item = runtime(str(profile))
    item.chrome, item.record.show_window = chrome, False
    return item


def _said(events):
    return outcomes(events), [kwargs["properties"].get("frames") for _args, kwargs in events]


@pytest.mark.usefixtures("time_to_answer")
@pytest.mark.parametrize("own_page", [False, True], ids=["in another site's page", "in its own page"])
async def test_what_a_sites_frame_saved_is_deleted_and_another_sites_is_kept(tmp_path, reset_records, own_page):  # noqa: F811
    profile = tmp_path / "chrome-profile"
    with _pages() as port:
        async with _chrome(tmp_path, profile, 1, site_profile=str(profile)) as (chrome, browser):
            site = Site(browser, port, own_page)
            assert await site.show(site.signs_in) == ("yes", "yes")
            assert await site.show(site.only_reads) == ("yes", "yes")

            records.end(str(profile), site.site)
            item = _session(profile, chrome)
            await cleanup.clear_running(owner(item), str(profile), "127.0.0.1", "revoked")

            assert _said(reset_records) == (["cleared"], ["watched"])
            assert await site.show(site.only_reads) == ("null", "yes")


@pytest.mark.usefixtures("time_to_answer")
@pytest.mark.parametrize("how", ["running", "approved again", "at launch"])
async def test_a_restart_keeps_what_was_saved_and_the_clear_after_it_deletes_it(tmp_path, reset_records, how):  # noqa: F811
    profile = tmp_path / "chrome-profile"
    with _pages() as port:
        async with _chrome(tmp_path, profile, 1, site_profile=str(profile)) as (_, browser):
            site = Site(browser, port, own_page=False)
            assert await site.show(site.signs_in) == ("yes", "yes")
        if how == "at launch":
            records.end(str(profile), site.site)
        async with _chrome(tmp_path, profile, 2, site_profile=str(profile)) as (chrome, browser):
            site, item = Site(browser, port, own_page=False), _session(profile, chrome)
            await cleanup.recover_launch(item)
            if how != "at launch":
                assert reset_records == []
                if how == "running":
                    assert await site.show(site.only_reads) == ("yes", "yes")
                else:  # a new approval starts with an empty record
                    records.arm(str(profile), site.site)
                    assert records.frames(str(profile), "127.0.0.1") == ((), True)
                records.end(str(profile), site.site)
                await cleanup.clear_running(owner(item), str(profile), "127.0.0.1", "revoked")
            assert _said(reset_records) == (["cleared"], ["watched"])
            assert await site.show(site.only_reads) == ("null", "yes")


@pytest.mark.usefixtures("time_to_answer")
@pytest.mark.parametrize("how", ["running", "at launch"])
async def test_a_database_saved_before_a_restart_is_deleted_with_no_page_opened_since(tmp_path, reset_records, how):  # noqa: F811
    """Chrome leaves databases out of its list until something in the browser has used one: here nothing has."""
    profile = tmp_path / "chrome-profile"
    with _pages() as port:
        async with _chrome(tmp_path, profile, 1, site_profile=str(profile)) as (_, browser):
            site = Site(browser, port, own_page=False)
            assert await site.show(site.only_reads, SAVE_DATABASE) == ("yes", "yes")
            assert await site.show(site.only_reads, READ_DATABASE) == ("yes", "yes")
        if how == "at launch":
            records.end(str(profile), site.site)
        async with _chrome(tmp_path, profile, 2, site_profile=str(profile)) as (chrome, browser):
            site, item = Site(browser, port, own_page=False), _session(profile, chrome)
            await cleanup.recover_launch(item)
            if how == "running":
                records.end(str(profile), site.site)
                await cleanup.clear_running(owner(item), str(profile), "127.0.0.1", "revoked")
            assert _said(reset_records) == (["cleared"], ["watched"])
            assert await site.show(site.only_reads, READ_DATABASE) == ("null", "yes")


@pytest.mark.usefixtures("time_to_answer")
async def test_what_else_is_listed_is_deleted_when_chrome_does_not_say_its_databases_are_loaded(
        tmp_path, reset_records, monkeypatch):  # noqa: F811
    profile = tmp_path / "chrome-profile"
    monkeypatch.setattr(browser_stored_sites, "_LOAD_DATABASES", NEVER)
    with _pages() as port:
        async with _chrome(tmp_path, profile, 1, site_profile=str(profile)) as (chrome, browser):
            site = Site(browser, port, own_page=False)
            assert await site.show(site.signs_in) == ("yes", "yes")
            records.end(str(profile), site.site)
            await cleanup.clear_running(owner(_session(profile, chrome)), str(profile), "127.0.0.1", "revoked")
            assert _said(reset_records) == (["cleared"], ["partly_watched"])
            assert await site.show(site.only_reads) == ("null", "yes")


async def test_chromes_page_never_asks_for_the_list_itself(tmp_path):
    """Its answer would look like the clear's own, and could have been put together before the databases were loaded."""
    noting = """(() => { let real; window.asked = []; window.chrome ??= {};  // Chrome puts send there after this has run
        const send = (name, ...rest) => { asked.push(name); return real.call(chrome, name, ...rest) };
        Object.defineProperty(chrome, 'send', {get: () => real && send, set: given => { real = given }}) })()"""
    async with _chrome(tmp_path, tmp_path / "chrome-profile", 1) as (_, browser):
        page = (await browser.call("Target.createTarget", url="about:blank"))["targetId"]
        session = (await browser.call("Target.attachToTarget", targetId=page, flatten=True))["sessionId"]

        async def said(expression):
            answer = await browser.call_in(session, "Runtime.evaluate", expression=expression, awaitPromise=True, returnByValue=True)
            return answer["result"].get("value")
        await browser.call_in(session, "Page.enable")
        await browser.call_in(session, "Page.addScriptToEvaluateOnNewDocument", source=noting)
        await browser.call_in(session, "Page.navigate", url=SETTINGS_PAGE)

        async def asks():
            return bool(await said("location.protocol === 'chrome:' && document.readyState === 'complete' && asked.length"))
        await until(asks, True)  # so what the page asks for is seen
        await asyncio.sleep(1)
        assert "getAllSites" not in await said("asked")
        assert await said(browser_stored_sites._LIST.replace("DOMAIN", '"127.0.0.1"')) == []
        assert "getAllSites" in await said("asked")


@pytest.mark.usefixtures("time_to_answer")
async def test_no_reader_of_the_page_list_ever_gets_chromes_page(tmp_path, reset_records, monkeypatch):  # noqa: F811
    """Read over and over from before the page is made until after it closed. Chrome's own list does show it."""
    profile, stop, seen = tmp_path / "chrome-profile", Event(), Event()
    read, raw, given = browser_stored_sites.read, {}, set()

    async def later(*args):
        assert await asyncio.to_thread(seen.wait, ANSWER_LIMIT), "Chrome's list never showed the page"
        return await read(*args)
    monkeypatch.setattr(browser_stored_sites, "read", later)

    async with _chrome(tmp_path, profile, 1, site_profile=str(profile)) as (chrome, browser):
        before = await open_pages(browser)

        def reading():
            while not stop.is_set():
                with urlopen(f"http://{urlsplit(chrome.endpoint).netloc}/json/list", timeout=3) as answer:
                    for row in json.loads(answer.read()):
                        if row["type"] == "page" and row["id"] not in before:
                            raw.setdefault(row["id"], set()).add(row["url"])
                            seen.set()
                given.update(row["id"] for row in page_targets(chrome.endpoint))
                stop.wait(0.05 if seen.is_set() else 0)  # each reading uses up two of the machine's local ports for a while
        watching = asyncio.create_task(asyncio.to_thread(reading))
        records.end(str(profile), "http://127.0.0.1")
        try:
            await cleanup.clear_running(owner(_session(profile, chrome)), str(profile), "127.0.0.1", "revoked")
        finally:
            stop.set()
            await watching
        assert _said(reset_records) == (["cleared"], ["watched"])
        assert list(raw.values()) == [{SETTINGS_PAGE}]  # never with another address, or none, while it was being made
        assert given == before == await open_pages(browser)


async def test_a_browser_that_ended_with_the_page_open_starts_without_it(tmp_path):
    profile = tmp_path / "chrome-profile"

    async def kept():
        return any(SETTINGS_PAGE.encode() in path.read_bytes() for path in (profile / "Default" / "Sessions").glob("*"))
    async with _chrome(tmp_path, profile, 1) as (chrome, browser):
        await browser.call("Target.createTarget", url=SETTINGS_PAGE, background=True)
        await until(kept, True)  # Chrome would open it again from here
        chrome.process.kill()
        await chrome.process.wait()
        chrome.saved_profile = None  # CORSIA ended with it: its own close, which deletes this record, never ran
    assert await kept()
    async with _chrome(tmp_path, profile, 2) as (_, browser):
        assert not [row["url"] for row in await targets(browser, "page") if row["url"].startswith("chrome://settings")]


@pytest.mark.skipif(os.environ.get("CORSIA_BROWSER_E2E") != "1", reason="requires isolated host browser environment")
@pytest.mark.parametrize(("pane", "answers"), [(False, True), (True, True), (True, False)],
                         ids=["no pane", "pane open", "pane open, no answer from Chrome's page"])
async def test_the_agents_tabs_and_the_pane_stay_as_they_were(monkeypatch, pane, answers):
    if not answers:  # the page then stays open for the whole time a read can take
        monkeypatch.setattr(browser_stored_sites, "_LOAD_DATABASES", NEVER)
        monkeypatch.setattr(browser_stored_sites, "_LIST", NEVER)
    else:
        monkeypatch.setattr(browser_cdp, "BROWSER_CALL_TIMEOUT", ANSWER_LIMIT)
    with _pages() as port:
        around = f"http://localhost:{port}"
        async with running_browser() as (endpoint, command), browser_cdp.CdpClient(endpoint) as browser:
            await command("open", f"{around}/around?elsewhere")
            await command("tab", "new", f"{around}/ticking")
            await command("tab", "t1")
            before = await command("tab", "list"), await command("get", "url")
            assert "/around" in before[1] and "/ticking" in before[0]
            notices, told, frames, watches = [], [], [], []
            if pane:
                async def the_endpoint(*_args):
                    return endpoint

                async def report(metadata):
                    told.append(metadata)
                monkeypatch.setattr(browser_session_commands, "browser_endpoint", the_endpoint)
                monkeypatch.setattr(browser_pane, "PROCESS_OWNER", SimpleNamespace(browser_sessions=lambda: None))
                [shown] = [row["webSocketDebuggerUrl"] for row in page_targets(endpoint) if "/around" in row["url"]]
                known: list[set[str] | None] = [None]
                watches = [asyncio.create_task(one) for one in (
                    browser_pane.watch_targets("thread", lambda: notices.append("tab"), known),
                    browser_pane.browser_page_metadata.watch_page_metadata(shown, report), browser_screencast.PaneScreencast(shown, frames.append).run())]

                async def showing():
                    return bool(known[0] and told and frames)
                await until(showing, True)
            earlier = len(frames)

            assert await browser_site_clear.clear(endpoint, f"http://127.0.0.1:{port}", ask_chrome=True) is answers

            assert (await command("tab", "list"), await command("get", "url")) == before
            if pane:
                page = next(row["targetId"] for row in await targets(browser, "page") if "/around" in row["url"])
                await evaluate(browser, page, "document.body.style.background = 'red'")

                async def drew():
                    return len(frames) > earlier
                await until(drew, True)
                assert notices == [] and "chrome:" not in str(told) and not any(watch.done() for watch in watches)
                for watch in watches:
                    watch.cancel()
                await asyncio.gather(*watches, return_exceptions=True)
