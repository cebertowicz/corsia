"""How a pane finds its page: one lookup under way at a time, and never an answer from before a change."""
import asyncio

import pytest

from host_access import browser_pane, browser_pane_state
from host_access.browser_session_state import BrowserSessionError
from ws import browser_stream

PANE = ("thread-1", "pane-1")
OLD, NEW = "ws://page.test/old", "ws://page.test/new"


class LookupOwner:
    """The session owner, holding every page lookup until it is told the answer."""

    def __init__(self):
        self.lookups = []

    async def page_endpoint(self, _thread_id):
        self.lookups.append(asyncio.get_running_loop().create_future())
        return await self.lookups[-1]

    def under_way(self):
        return sum(not lookup.done() for lookup in self.lookups)


@pytest.fixture
def owner(monkeypatch):
    owner = LookupOwner()
    monkeypatch.setattr(browser_pane.PROCESS_OWNER, "browser_sessions", lambda: owner)
    yield owner
    browser_pane.clear_page_endpoint(*PANE)


def _ask(error="failed"):
    return asyncio.create_task(browser_pane._page_endpoint(*PANE, error))


async def _settle():
    for _ in range(20):  # long enough for one lookup too many to show
        await asyncio.sleep(0)


async def _started(owner, count):
    async with asyncio.timeout(2):
        while len(owner.lookups) < count:
            await asyncio.sleep(0)
    await _settle()


@pytest.mark.asyncio
async def test_a_panes_streams_that_start_together_share_one_lookup(owner):
    for error in ("The page went", None):  # a lookup that failed is not kept: the next one asks again
        streams = [_ask(f"stream {n}") for n in range(3)]
        await _started(owner, 1)
        assert len(owner.lookups) == 1
        if error:
            owner.lookups.pop().set_exception(BrowserSessionError(error))
            said = await asyncio.gather(*streams, return_exceptions=True)
            assert [str(refused) for refused in said] == ["stream 0", "stream 1", "stream 2"]
        else:
            owner.lookups[0].set_result(NEW)
            assert await asyncio.gather(*streams) == [NEW] * 3
    assert browser_pane.page_target(*PANE) == NEW


@pytest.mark.asyncio
@pytest.mark.parametrize("changes", [1, 3])
@pytest.mark.parametrize("old_fails", [False, True])
async def test_whoever_asks_after_a_change_gets_one_lookup_that_began_after_it(owner, changes, old_fails):
    before = _ask()
    await _started(owner, 1)
    after = []
    for _ in range(changes):
        browser_pane.clear_page_endpoint(*PANE)
        after += [_ask(), _ask()]
        await _settle()
    assert len(owner.lookups) == 1  # the old one is still under way, so the next waits for it
    if old_fails:
        owner.lookups[0].set_exception(BrowserSessionError("The page went"))
    else:
        owner.lookups[0].set_result(OLD)
    await _started(owner, 2)
    assert len(owner.lookups) == 2 and not any(asked.done() for asked in after)
    assert browser_pane.page_target(*PANE) is None  # the old answer is not kept for the pane
    owner.lookups[1].set_result(NEW)
    assert await asyncio.gather(*after) == [NEW] * len(after)
    assert browser_pane.page_target(*PANE) == NEW
    said, = await asyncio.gather(before, return_exceptions=True)
    assert str(said) == ("failed" if old_fails else OLD)


@pytest.mark.asyncio
async def test_a_change_as_a_lookup_ends_still_drops_its_answer(owner):
    before = _ask()
    await _started(owner, 1)
    owner.lookups[0].set_result(OLD)
    browser_pane.clear_page_endpoint(*PANE)
    after = _ask()
    await _started(owner, 2)
    owner.lookups[1].set_result(NEW)
    assert (await before, await after) == (OLD, NEW)


@pytest.mark.asyncio
async def test_a_pane_that_closes_during_a_lookup_starts_no_other_and_keeps_nothing(owner):
    before = _ask()
    await _started(owner, 1)
    browser_pane.clear_page_endpoint(*PANE)
    waiting = _ask()
    await _settle()
    for asked in (before, waiting):  # the pane left: its streams go first, then its page
        asked.cancel()
    await asyncio.gather(before, waiting, return_exceptions=True)
    browser_pane.clear_page_endpoint(*PANE)
    owner.lookups[0].set_result(OLD)
    await _settle()
    assert len(owner.lookups) == 1
    assert browser_pane.page_target(*PANE) is None
    assert not browser_pane._page_lookups and not browser_pane._outdated_lookups


def _streams_that_ask(monkeypatch, found):
    """The pane's three streams, each asking for its page through the product's own path and then staying on it."""
    async def stream(*_args):
        found.append(await browser_pane._page_endpoint(*PANE, "failed"))
        await asyncio.Future()

    async def watch(*_args):
        await asyncio.Future()

    for name in ("screencast", "watch_page_metadata", "watch_file_chooser"):
        monkeypatch.setattr(browser_pane, name, stream)
    monkeypatch.setattr(browser_pane, "watch_targets", watch)
    monkeypatch.setattr(browser_stream, "emit_product_event", lambda *_args, **_kwargs: None)


@pytest.mark.asyncio
async def test_a_tab_change_while_a_pane_starts_leaves_one_lookup_under_way(monkeypatch, owner):
    found, notices = [], []
    _streams_that_ask(monkeypatch, found)
    following = asyncio.create_task(browser_stream._follow_page(*PANE, object(), notices.append))
    try:
        await _started(owner, 1)
        browser_pane_state.target_changed(PANE[0])
        async with asyncio.timeout(2):
            while not notices:
                await asyncio.sleep(0.01)
        await _settle()
        assert len(owner.lookups) == 1
        owner.lookups[0].set_result(OLD)
        await _started(owner, 2)
        owner.lookups[1].set_result(NEW)
        await _settle()
        assert found == [NEW] * 3 and len(owner.lookups) == 2
    finally:
        following.cancel()
        await asyncio.gather(following, return_exceptions=True)


@pytest.mark.asyncio
async def test_a_stream_that_reconnects_leaves_one_lookup_under_way(monkeypatch, owner):
    monkeypatch.setattr(browser_stream, "PANE_RETRY_DELAYS", (0, 0))
    lost, found, most = [True, True], [], 0

    async def connect():
        if lost:
            lost.pop()
            raise BrowserSessionError("the stream went")
        found.append(await browser_pane._page_endpoint(*PANE, "failed"))
        await asyncio.Future()

    other = _ask()  # another of the pane's streams is still finding the page
    await _started(owner, 1)
    streams = [asyncio.create_task(browser_stream._retry_pane_connection(*PANE, "stream", "stream ended", connect)) for _ in range(2)]
    try:
        for answer in (OLD, NEW):
            await _settle()
            most = max(most, owner.under_way())
            owner.lookups[-1].set_result(answer)
        await _settle()
        assert most == 1 and len(owner.lookups) == 2
        assert (await other, found) == (OLD, [NEW, NEW])
    finally:
        for stream in streams:
            stream.cancel()
        await asyncio.gather(*streams, return_exceptions=True)
