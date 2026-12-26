"""Real Chrome: after a clear, the tabs that showed the site have nowhere to go back to and stay on their page.

The watch, the record and the clear are the product's own, as in test_browser_site_frame_keys_e2e: the site is 127.0.0.1
and every other page is on localhost.
"""
import asyncio
import contextlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Event, Thread

import pytest

from host_access import browser_grant_records as records
from tests.test_browser_site_clear_frames_e2e import attach, evaluate, frames_in, open_alone, open_page, open_pages, typed, until
from tests.test_browser_site_frame_keys_e2e import outcomes, watched_site  # noqa: F401 - outcomes is a fixture

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


async def until_loaded(world, page, url):
    await until(lambda: evaluate(world.browser, page, "document.readyState + ' ' + location.href"), f"complete {url}")
    return True


async def go(world, page, url):
    await evaluate(world.browser, page, f"void (location.href = '{url}')")
    await until_loaded(world, page, url)


async def entries(world, page):
    session = await attach(world.browser, page)
    answer = await asyncio.wait_for(world.browser.call_in(session, "Page.getNavigationHistory"), 5)
    return [entry["url"] for entry in answer["entries"]]


async def after_going(world, page, way):
    """Where the tab is once its page's script has gone back or forward."""
    await evaluate(world.browser, page, f"setTimeout(() => history.{way}(), 0)")
    await asyncio.sleep(0.6)
    return await evaluate(world.browser, page, "location.href")


async def been_at_the_site(world, how):
    """A tab that showed the site and now shows a page of another site with something typed in it."""
    browser, last = world.browser, f"{world.around}/around?elsewhere"
    if how in ("its own page", "a blob: page of the site"):
        page = await open_alone(browser, f"{world.site}/account?in")
        if how != "its own page":
            await evaluate(browser, page, "void (location.href = URL.createObjectURL(new Blob(['<p>'], {type: 'text/html'})))")
            await until(lambda: evaluate(browser, page, "location.protocol + document.readyState"), "blob:complete")
    else:
        page = await open_page(browser, f"{world.around}/around?{'nested' if how == 'a nested frame' else 'account'}",
                               2 if how == "a nested frame" else 1)
    if how == "a frame that moved on":  # the page around it stays
        await evaluate(browser, page, "void (document.querySelector('iframe').src = 'http://other.localhost:' + location.port + '/')")

        async def shown():
            return [await evaluate(browser, frame, "location.hostname") for frame in await frames_in(browser, page)]
        await until(shown, ["other.localhost"])
    else:
        await go(world, page, last)
    await evaluate(browser, page, "document.getElementById('typed').value = 'half typed'")
    return page


WAYS = ["its own page", "a blob: page of the site", "a frame", "a nested frame", "a frame that moved on"]


async def test_the_tabs_that_showed_the_site_forget_and_another_keeps_its_history(tmp_path, outcomes):  # noqa: F811
    async with watched_site(tmp_path) as world:
        tabs = {how: await been_at_the_site(world, how) for how in WAYS}
        other = await open_alone(world.browser, f"{world.around}/first")
        await go(world, other, f"{world.around}/around?elsewhere")
        assert all([len(await entries(world, page)) > 1 for page in (*tabs.values(), other)])
        before = {page: await evaluate(world.browser, page, "location.href") for page in tabs.values()}

        await world.clear()

        assert world.saw_all and outcomes[0]["outcome"] == "cleared"
        for how, page in tabs.items():
            assert await entries(world, page) == [before[page]], how
            assert await after_going(world, page, "back") == before[page], how
            assert await after_going(world, page, "forward") == before[page], how
            assert await typed(world.browser, page) == "half typed", how
        assert await after_going(world, other, "back") == f"{world.around}/first"


async def test_a_page_of_the_site_ahead_of_the_tab_is_forgotten_too(tmp_path, outcomes):  # noqa: F811
    async with watched_site(tmp_path) as world:
        page = await open_alone(world.browser, f"{world.around}/first")
        await go(world, page, f"{world.site}/account?in")
        assert await after_going(world, page, "back") == f"{world.around}/first"

        await world.clear()

        assert outcomes[0]["outcome"] == "cleared"
        assert await after_going(world, page, "forward") == f"{world.around}/first"


async def test_when_the_watch_missed_a_frame_every_tab_forgets(tmp_path, outcomes):  # noqa: F811
    async with watched_site(tmp_path) as world:
        other = await open_alone(world.browser, f"{world.around}/first")
        await go(world, other, f"{world.around}/last")
        records.frame_missed(world.profile, world.domain)

        await world.clear()

        assert not world.saw_all and outcomes[0]["outcome"] == "cleared"
        assert await after_going(world, other, "back") == f"{world.around}/last"


async def test_a_frame_of_a_page_that_came_back_is_still_watched(tmp_path, outcomes):  # noqa: F811
    """Chrome kept the page in memory, so Back shows the same document with the same frame."""
    async with watched_site(tmp_path) as world:
        page = await open_page(world.browser, f"{world.around}/around?elsewhere", 1)
        await evaluate(world.browser, page, "void (window.kept = 'yes')")
        await go(world, page, f"{world.around}/last")
        assert await after_going(world, page, "back") == f"{world.around}/around?elsewhere"
        assert await evaluate(world.browser, page, "window.kept") == "yes"
        await evaluate(world.browser, page, f"void (document.querySelector('iframe').src = '{world.site}/account?in')")
        await world.keys(1)
        assert world.watch.tabs.of(world.domain) == {page}
        await go(world, page, f"{world.around}/last")

        await world.clear()

        assert world.saw_all and outcomes[0]["outcome"] == "cleared"
        assert await after_going(world, page, "back") == f"{world.around}/last"


async def test_the_agents_tab_stays_its_tab_and_its_back_stays_on_the_page(tmp_path, outcomes):  # noqa: F811
    async with watched_site(tmp_path) as world:
        last = f"{world.around}/last"
        await world.attached("open", f"{world.site}/account?in")
        await world.attached("open", last)
        listed = await world.attached("tab", "list")
        assert last in listed

        await world.clear()

        assert outcomes[0]["outcome"] == "cleared"
        assert await world.attached("tab", "list") == listed
        await world.attached("back")
        assert f'"{last}"' in await world.attached("get", "url")


async def _no_wait():
    pass


@contextlib.contextmanager
def slow_from_the_second_time():
    """Its port, and two events: the page was asked for again, and it may answer that now."""
    again, answer = Event(), Event()
    times = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/held":
                times.append(1)
                if len(times) > 1:
                    again.set()
                    answer.wait(30)
            with contextlib.suppress(OSError):  # the browser has given the page up
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                # The unload listener keeps Chrome from holding the page in memory, which a Back would show at once.
                self.wfile.write(b"<input id=typed><script>addEventListener('unload', () => {})</script>")

        def log_message(self, *_args):
            pass
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server.server_port, again, answer
    finally:
        answer.set()
        server.shutdown()
        server.server_close()
        thread.join()


@pytest.mark.parametrize("how", ["loading", "reloading"])
async def test_a_tab_in_mid_load_forgets_and_the_agent_goes_on_in_it(how, tmp_path, outcomes):  # noqa: F811
    async with watched_site(tmp_path) as world:
        with slow_from_the_second_time() as (port, again, answer):
            held, last = f"http://localhost:{port}/held", f"{world.around}/last"
            for url in (held, f"{world.site}/account?in", last) if how == "loading" else (f"{world.site}/account?in", held):
                await world.attached("open", url)
            [page] = [page for page in await open_pages(world.browser) if len(await entries(world, page)) > 1]
            agent, world.attached = world.attached, _no_wait  # it would wait for the load
            await evaluate(world.browser, page, f"void (location.href = '{held}')" if how == "loading"
                           else "setTimeout(() => location.reload(), 0)")
            assert await asyncio.to_thread(again.wait, 10)
            asyncio.get_running_loop().call_later(1, answer.set)

            await world.clear()

            assert outcomes[0]["outcome"] == "cleared"
            assert await until_loaded(world, page, held)
            assert not any(url.startswith(world.site) for url in await entries(world, page))
            assert f'"{held}"' in await agent("get", "url")
            assert await agent("snapshot")


async def test_a_tab_on_its_way_to_the_site_closes_once_it_is_there(tmp_path, outcomes):  # noqa: F811
    async with watched_site(tmp_path) as world:
        with slow_from_the_second_time() as (port, again, answer):
            page = await open_alone(world.browser, f"http://127.0.0.1:{port}/held")
            await go(world, page, f"{world.around}/last")
            await world.attached()
            world.attached = _no_wait  # it would wait for the load
            await evaluate(world.browser, page, "setTimeout(() => history.back(), 0)")
            assert await asyncio.to_thread(again.wait, 10)
            asyncio.get_running_loop().call_later(1, answer.set)

            await world.clear()

            assert len(outcomes) == 1 and outcomes[0]["outcome"] != "clear_failed"
            assert page not in await open_pages(world.browser)
