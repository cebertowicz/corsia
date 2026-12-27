"""Real Chrome: what a recorded site's frame saved inside another page is deleted by the clear after that page closed.

The keeper's connection, the frame watch, the record and the clear at a grant's end are the product's own. The site and
its pages are those of test_browser_site_clear_frames_e2e: 127.0.0.1 or site.localhost, framed by pages on localhost.
"""
import asyncio
import contextlib
from types import SimpleNamespace

import pytest

from host_access import browser_grant_cleanup as cleanup, browser_grant_records as records, browser_ua_hints
from host_access.browser_frame_watch import FrameWatch
from host_access.browser_ua_hints import PageKeeper
from tests.test_browser_site_clear_frames_e2e import READ_MARK, evaluate, frames_in, open_alone, open_page, open_pages, site_and_browser, until

MEMORY = (records._states, records._grants, records._generation, records._fences, records._watched, records._listeners)


@pytest.fixture(autouse=True)
def outcomes(monkeypatch):
    for rows in MEMORY:
        rows.clear()
    seen = []
    monkeypatch.setattr(cleanup, "emit_product_event", lambda *_args, **kwargs: seen.append(kwargs["properties"]))
    yield seen
    for rows in MEMORY:
        rows.clear()


CLEARED = [{"outcome": "cleared", "cause": "revoked", "frames": "partly_watched"}]


class Watched:
    def __init__(self, profile, host, port, endpoint, browser, attached):
        self.profile, self.domain, self.site, self.around = profile, host, f"http://{host}:{port}", f"http://localhost:{port}"
        self.endpoint, self.browser, self.attached, self.watch = endpoint, browser, attached, FrameWatch(profile)

    async def close(self, page):
        await self.attached()
        await self.browser.call("Target.closeTarget", targetId=page)

    async def gone(self, page):
        async def still_open():
            return page in await open_pages(self.browser)
        await until(still_open, False)

    async def keys(self, count):
        async def recorded():
            return len(records.frames(self.profile, self.domain)[0])
        await until(recorded, count)

    async def unanswered(self):
        return len(self.watch._steps)

    async def clear(self):
        runtime = SimpleNamespace(
            # show_window: these tests are about the keys the watch recorded, so the clear goes by those and not by Chrome's
            # list. Its event then always says partly watched; saw_all is the watch's own word.
            record=SimpleNamespace(profile=self.profile, site_profile=self.profile, copy_of=None, thread_id="thread", binding=None,
                                   show_window=True),
            action_lock=asyncio.Lock(), command_lock=asyncio.Lock(), attempt=None, leftover=False,
            chrome=SimpleNamespace(endpoint=self.endpoint, closed=False, frames=self.watch))
        owner = SimpleNamespace(_owner_lock=asyncio.Lock(), _grant_cleanup_lock=asyncio.Lock(), _sessions={"thread": runtime})
        await self.attached()
        # Chrome's own new-tab page is open too, and can take seconds to answer the watch. Until it has, the watch says it
        # may have missed something, whatever the site's frames did.
        await until(self.unanswered, 0)
        self.saw_all = await self.watch.written(self.domain) and records.frames(self.profile, self.domain)[1]
        records.end(self.profile, self.site)
        await cleanup.clear_running(owner, self.profile, self.domain, "revoked")

    async def saved(self, path):
        """What the site's frame finds in its saved data when a page on localhost shows it again."""
        [frame] = await frames_in(self.browser, await open_page(self.browser, f"{self.around}{path}", 1))
        return await evaluate(self.browser, frame, READ_MARK)


@contextlib.asynccontextmanager
async def watched_site(tmp_path, host="127.0.0.1", *, armed=True):
    async with site_and_browser() as (port, endpoint, browser, attached):
        world = Watched(str(tmp_path / "profile"), host, port, endpoint, browser, attached)
        if armed:
            records.arm(world.profile, world.site)
        await world.watch.start()
        keeper = await PageKeeper.start(endpoint, None, world.watch)
        assert keeper is not None
        world.keeper = keeper
        try:
            yield world
        finally:
            await keeper.stop()
            await world.watch.stop()


async def _sessions_since(world, before):
    return len(world.watch._sessions.keys() - before.keys())


@pytest.mark.integration
@pytest.mark.asyncio
@pytest.mark.parametrize("how", ["in the page", "moved there", "removed", "nested", "let go and attached again", "open before the site was recorded"])
async def test_what_a_closed_frame_saved_is_deleted(how, tmp_path, outcomes):
    async with watched_site(tmp_path, armed=how != "open before the site was recorded") as world:
        browser, frame = world.browser, "document.querySelector('iframe')"
        if how == "moved there":
            page = await open_page(browser, f"{world.around}/around?elsewhere", 1)
            await evaluate(browser, page, f"void ({frame}.src = '{world.site}/account?in')")
            await until(lambda: evaluate(browser, page, f"{frame}.src"), f"{world.site}/account?in")
        elif how in ("nested", "let go and attached again"):
            page = await open_page(browser, f"{world.around}/around?nested", 2)
        else:
            page = await open_page(browser, f"{world.around}/around?account", 1)
        if how == "let go and attached again":  # as PageKeeper does when Chrome refuses a frame's release as too late
            await world.keys(1)
            before = dict(world.watch._sessions)
            middle = next(one.around for one in before.values() if one.inside)
            world.keeper._releases[0] = before[middle].around
            await world.keeper._answered(0, {"code": browser_ua_hints._SESSION_GONE})
            await until(lambda: _sessions_since(world, before), 2)  # the frame, and the one inside it
        if how == "removed":
            await evaluate(browser, page, f"{frame}.remove()")
            await until(lambda: frames_in(browser, page), [])
        if how == "open before the site was recorded":
            assert records.frames(world.profile, world.domain) == ((), False)
            await asyncio.to_thread(records.arm, world.profile, world.site)
        await world.keys(1)
        await world.close(page)
        await world.gone(page)

        await world.clear()

        assert world.saw_all and outcomes == CLEARED
        assert await world.saved("/later") == "null"


@pytest.mark.integration
@pytest.mark.asyncio
@pytest.mark.parametrize("around", ["localhost", "site.localhost"])
@pytest.mark.parametrize("closed_for", [0, 3])
async def test_what_a_frame_on_another_host_of_the_site_saved_is_deleted(around, closed_for, tmp_path, outcomes):
    """The page around the frame is another site's, or the site's own."""
    async with watched_site(tmp_path, "site.localhost") as world:
        port = world.site.rsplit(":", 1)[1]
        page = await open_page(world.browser, f"http://{around}:{port}/second?in", 1 if around == "localhost" else 0)
        await world.close(page)
        if closed_for:
            await world.gone(page)
            await asyncio.sleep(closed_for)

        await world.clear()

        assert world.saw_all and outcomes == CLEARED
        if around == "localhost":
            assert await world.saved("/second") == "null"
        else:  # inside the site's own page the host uses the same saved data as in a page of its own
            again = await open_alone(world.browser, f"http://second.site.localhost:{port}/account")
            assert await evaluate(world.browser, again, READ_MARK) == "null"


@pytest.mark.integration
@pytest.mark.asyncio
@pytest.mark.parametrize("armed", [True, False])
async def test_a_frame_of_the_site_that_can_save_nothing_is_not_missed(armed, tmp_path):
    """A sandboxed frame, opened after the site was recorded or before it."""
    async with watched_site(tmp_path, armed=armed) as world:
        await open_page(world.browser, f"{world.around}/around?sandboxed", 1)
        if not armed:
            await asyncio.to_thread(records.arm, world.profile, world.site)

        async def read():
            shown = any(frame.site[1] == world.domain for frame in world.watch._frames.values())
            return shown and await world.watch.written(world.domain)
        await until(read, True)
        assert records.frames(world.profile, world.domain) == ((), True)


@pytest.mark.integration
@pytest.mark.asyncio
async def test_a_frame_opened_while_the_connection_was_down_is_read_once_it_is_back(tmp_path, monkeypatch, outcomes):
    async with watched_site(tmp_path) as world:
        back, reconnect = asyncio.Event(), PageKeeper._reconnect

        async def later(keeper):
            await back.wait()
            return await reconnect(keeper)
        monkeypatch.setattr(PageKeeper, "_reconnect", later)

        async def caught_up():
            return world.keeper._caught_up
        await until(caught_up, True)  # one dropped before that is not made again
        await world.keeper._cdp.socket.close()
        page = await open_page(world.browser, f"{world.around}/around?account", 1)
        assert records.frames(world.profile, world.domain) == ((), False)
        back.set()
        await world.keys(1)
        await world.close(page)
        await world.gone(page)

        await world.clear()

        assert not world.saw_all and outcomes == CLEARED
        assert await world.saved("/later") == "null"


@pytest.mark.integration
@pytest.mark.asyncio
async def test_a_frame_with_a_very_long_address_does_not_end_the_watch(tmp_path, outcomes):
    async with watched_site(tmp_path) as world:
        first = world.keeper._cdp
        page = await open_page(world.browser, f"{world.around}/around?elsewhere", 1)
        # Past the 1 MiB a message may have by default. Chrome sends the whole address in the frame's event.
        await evaluate(world.browser, page, "(() => { const added = document.createElement('iframe'); added.id = 'long'; "
                       "added.onload = () => { window.loaded = true }; added.src = 'data:text/html,' + 'x'.repeat(1500000); "
                       "document.body.append(added) })()")
        await until(lambda: evaluate(world.browser, page, "window.loaded === true"), True)
        framed = await open_page(world.browser, f"{world.around}/around?account", 1)
        await world.keys(1)
        assert world.keeper._cdp is first
        await world.close(framed)
        await world.gone(framed)

        await world.clear()

        assert world.saw_all and outcomes == CLEARED
        assert await world.saved("/later") == "null"
