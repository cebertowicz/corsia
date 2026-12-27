"""When a site is cleared, the open tabs that showed it forget their history, and the others keep theirs."""
from __future__ import annotations

import asyncio
import logging
from types import SimpleNamespace

import pytest

from host_access import browser_grant_cleanup as cleanup, browser_grant_records as records
from host_access import browser_site_clear
from host_access.browser_session_state import CdpCallError
from tests.test_browser_frame_watch import World
from tests.test_browser_grant_cleanup import owner, runtime
from tests.test_browser_site_clear import FakeCdp

SITE = "https://login.example.com"
DOMAIN = "example.com"
KEY = f"{SITE}/^0https://outer.org"
OUTER = "https://outer.org/"
MEMORY = (records._states, records._grants, records._generation, records._fences, records._watched, records._listeners,
          records._signed_in_unrecorded)


@pytest.fixture(autouse=True)
def events(monkeypatch):
    for rows in MEMORY:
        rows.clear()
    seen: list[dict] = []
    monkeypatch.setattr(cleanup, "emit_product_event", lambda *_args, **kwargs: seen.append(kwargs["properties"]))
    yield seen
    for rows in MEMORY:
        rows.clear()


@pytest.fixture
def profile(tmp_path):
    return str(tmp_path / "profile")


def failed(reason: str) -> CdpCallError:
    return CdpCallError("This page couldn't be checked", reason)


class TabsCdp(FakeCdp):
    """Open tabs, each with the addresses it has been at; the last one is where it is."""

    def __init__(self, **tabs: list[str]) -> None:
        super().__init__()
        self.histories = {tab: list(urls) for tab, urls in tabs.items()}
        self.pages = [{"type": "page", "targetId": tab, "url": urls[-1]} for tab, urls in tabs.items()]
        self.answers: dict[tuple[str, str], Exception | None] = {}  # (tab, method): raised, or None for no answer
        self.closes: tuple[str, str] | None = None  # (tab, method): the tab goes as this is asked of it

    async def call_in(self, session, method, **params):
        asked = (params.get("targetId") or session, method)
        if asked == self.closes:
            self.pages = [page for page in self.pages if page["targetId"] != asked[0]]
            raise CdpCallError("This page couldn't be checked", browser_site_clear.GONE[0])
        if asked in self.answers:
            if (error := self.answers[asked]) is None:
                await asyncio.Event().wait()
            else:
                raise error
        answer = await super().call_in(session, method, **params)
        if method == "Page.getNavigationHistory" and session in self.histories:
            return {"entries": [{"id": n, "url": url} for n, url in enumerate(self.histories[session])]}
        if method == "Page.resetNavigationHistory":
            self.histories[session] = self.histories[session][-1:]
        return answer

    def forgot(self) -> set[str]:
        return {session for method, session in self.sessions if method == "Page.resetNavigationHistory"}


@pytest.fixture
def chrome(monkeypatch):
    def use(cdp):
        monkeypatch.setattr(browser_site_clear.browser_cdp, "CdpClient", lambda *_a, **_kw: cdp)
        monkeypatch.setattr(browser_site_clear.browser_cdp, "BROWSER_CALL_TIMEOUT", 0.2)
        return cdp
    return use


def noted(*tabs: str):
    async def tell():
        return frozenset(tabs)
    return tell


async def unknown():
    return None


# The clear


@pytest.mark.parametrize("been", [f"{SITE}/account", "https://example.com/", "http://a.b.example.com:8080/", f"blob:{SITE}/1b2c"])
async def test_a_tab_whose_history_names_the_site_forgets_it_and_another_keeps_its_own(chrome, been):
    cdp = chrome(TabsCdp(moved=[OUTER, been, OUTER], other=["https://a.org/", "https://example.com.evil.org/", "https://b.org/"]))
    await browser_site_clear.clear("ws://test", SITE, tabs=noted())
    assert cdp.histories == {"moved": [OUTER], "other": ["https://a.org/", "https://example.com.evil.org/", "https://b.org/"]}


async def test_a_tab_the_watch_noted_forgets_though_its_history_names_only_others(chrome):
    cdp = chrome(TabsCdp(framed=[OUTER, "https://b.org/"], other=[OUTER, "https://b.org/"]))
    await browser_site_clear.clear("ws://test", SITE, tabs=noted("framed", "closed-since"))
    assert cdp.forgot() == {"framed"}


@pytest.mark.parametrize("tabs", [None, unknown], ids=["no watch", "the watch may have missed one"])
async def test_when_it_is_not_known_which_tabs_showed_the_site_every_tab_forgets(chrome, tabs):
    cdp = chrome(TabsCdp(one=[OUTER, "https://b.org/"], two=["https://c.org/", "https://d.org/"], new=["about:blank"]))
    await browser_site_clear.clear("ws://test", SITE, tabs=tabs)
    assert cdp.forgot() == {"one", "two"}  # a tab that has been nowhere else has nothing to forget


async def test_tabs_forget_after_the_sites_pages_close_and_before_the_deletes(chrome):
    cdp = chrome(TabsCdp(open=[SITE], moved=[SITE, OUTER]))
    await browser_site_clear.clear("ws://test", SITE, tabs=noted())
    order = [method for method, _ in cdp.calls]
    deletes = [order.index(method) for method in ("Network.deleteCookies", "Storage.clearDataForOrigin")]
    assert order.index("Target.closeTarget") < order.index("Page.resetNavigationHistory") < min(deletes)
    assert cdp.forgot() == {"moved"}


async def test_the_tabs_are_asked_for_only_once_the_sites_pages_have_closed(chrome):
    """A tab that showed the site while the clear was closing pages is among them."""
    cdp = chrome(TabsCdp(open=[SITE], late=[OUTER, "https://b.org/"]))

    async def tell():
        assert [page["targetId"] for page in cdp.pages] == ["late"]
        return frozenset({"late"})
    await browser_site_clear.clear("ws://test", SITE, tabs=tell)
    assert cdp.forgot() == {"late"}


@pytest.mark.parametrize("method", ["Page.getNavigationHistory", "Page.resetNavigationHistory"])
async def test_a_tab_that_closes_meanwhile_does_not_fail_the_clear(chrome, method):
    cdp = chrome(TabsCdp(goes=[SITE, OUTER], stays=[SITE, OUTER]))
    cdp.closes = ("goes", method)
    await browser_site_clear.clear("ws://test", SITE, tabs=noted())
    assert cdp.histories["stays"] == [OUTER]


@pytest.mark.parametrize("method", ["Page.getNavigationHistory", "Page.resetNavigationHistory"])
@pytest.mark.parametrize("error", [failed("An error"), None], ids=["an error", "no answer"])
async def test_a_tab_that_stays_and_does_not_forget_fails_the_clear(chrome, method, error):
    cdp = chrome(TabsCdp(moved=[SITE, OUTER]))
    cdp.answers["moved", method] = error
    with pytest.raises(CdpCallError if error else TimeoutError):
        await browser_site_clear.clear("ws://test", SITE, tabs=noted())
    assert not any(called.startswith("Storage.clear") for called, _ in cdp.calls)


async def test_a_tab_that_shows_the_site_again_fails_the_clear(chrome, monkeypatch):
    cdp = chrome(TabsCdp(moved=[SITE, OUTER]))
    answer = cdp.call_in

    async def call_in(session, method, **params):
        if method == "Page.resetNavigationHistory":
            cdp.histories["moved"].pop()
            cdp.pages[0]["url"] = SITE
        return await answer(session, method, **params)
    monkeypatch.setattr(cdp, "call_in", call_in)
    with pytest.raises(RuntimeError, match="still open"):
        await browser_site_clear.clear("ws://test", SITE, tabs=noted())


@pytest.mark.parametrize("entries", [None, "x", [None]])
async def test_a_history_that_does_not_read_as_expected_fails_the_clear(chrome, entries, monkeypatch):
    cdp = chrome(TabsCdp(moved=[SITE, OUTER]))
    answer = cdp.call_in

    async def call_in(session, method, **params):
        return {"entries": entries} if method == "Page.getNavigationHistory" else await answer(session, method, **params)
    monkeypatch.setattr(cdp, "call_in", call_in)
    with pytest.raises(RuntimeError, match="tab history"):
        await browser_site_clear.clear("ws://test", SITE, tabs=noted())


# The note of which tab showed the site


@pytest.fixture
async def world(profile):
    made = World(profile)
    records.arm(profile, SITE)
    await made.watch.start()
    made.watch.connected(made.cdp)  # type: ignore[arg-type]
    yield made
    await made.watch.stop()


async def tab(world, name: str) -> None:
    await world.page(name, targetInfo={"type": "page", "url": "about:blank", "targetId": name.upper()})


async def test_the_watch_notes_each_tab_that_showed_the_site_in_its_page_or_in_any_frame(world):
    for name in ("own", "framed", "nested", "never"):
        await tab(world, name)
    await world.shows("own", "OWN", SITE)
    await world.shows("own", "OWN", OUTER)
    await world.shows("framed", "FRAMED", OUTER)
    await world.shows("framed", "f", f"{SITE}/pay", parent="FRAMED")  # a frame in the page's own process
    await world.shows("framed", "f", "https://b.org/", parent="FRAMED")
    await world.shows("nested", "NESTED", OUTER)
    await world.frame("middle", ident="M", around="nested")
    await world.shows("middle", "M", "https://ads.net/", parent="NESTED")
    await world.frame("inner", ident="I", around="middle")
    await world.shows("inner", "I", "https://pay.example.com/", parent="M")
    await world.tells("Target.detachedFromTarget", "middle", sessionId="inner")
    await world.shows("never", "NEVER", OUTER)
    assert world.watch.tabs.of(DOMAIN) == {"OWN", "FRAMED", "NESTED"}
    assert world.watch.tabs.of("outer.org") == set()  # not a recorded site, so nothing is noted of it


async def _framed_and_gone(world, *, shown: bool = True) -> None:
    """A page with a frame of the site, and another site's frame in that one, whose sessions have just ended."""
    await tab(world, "page")
    await world.shows("page", "PAGE", OUTER)
    await world.frame("frame", ident="F", around="page")
    if shown:
        await world.shows("frame", "F", SITE, parent="PAGE")
        await world.frame("inner", ident="N", around="frame")
        await world.shows("inner", "N", "https://ads.net/", parent="F")
        await world.answer()
    await world.tells("Target.detachedFromTarget", "page", sessionId="frame")
    assert not await world.watch.written(DOMAIN)  # Chrome can still attach them again


async def test_a_page_that_moves_on_leaves_no_frame_to_wait_for(world):
    await tab(world, "other")
    await _framed_and_gone(world)
    await world.shows("other", "OTHER", "https://b.org/")  # another tab's page says nothing of this one's frames
    assert not await world.watch.written(DOMAIN)
    await world.shows("page", "PAGE", "https://b.org/")
    assert await world.recorded() == ((KEY,), True)
    assert world.watch.tabs.of(DOMAIN) == {"PAGE"}


async def test_a_frame_that_moves_on_leaves_only_its_own_frames(world):
    await tab(world, "page")
    await world.shows("page", "PAGE", OUTER)
    await world.answer()
    for frame, inner in (("M", "F"), ("K", "G")):  # two frames of the page's own process, each with one of the site
        await world.shows("page", frame, f"{OUTER}{frame}", parent="PAGE")
        await world.frame(inner, ident=inner, around="page")
        await world.shows(inner, inner, SITE, parent=frame)
        await world.answer()
        await world.tells("Target.detachedFromTarget", "page", sessionId=inner)
    await world.shows("page", "M", f"{OUTER}next", parent="PAGE")
    assert set(world.watch._away) == {"G"}
    await world.shows("page", "K", f"{OUTER}next", parent="PAGE")
    assert await world.recorded() == ((KEY,), True)


async def test_a_frame_that_had_shown_nothing_is_waited_for_when_its_page_moves_on_and_missed_when_the_tab_ends(world):
    await _framed_and_gone(world, shown=False)
    await world.shows("page", "PAGE", "https://b.org/")
    await world.answer()
    assert not await world.watch.written(DOMAIN)
    await world.tells("Target.detachedFromTarget", sessionId="page")
    assert await world.watch.written(DOMAIN)
    assert records.frames(world.profile, DOMAIN)[1] is False


async def test_a_page_reported_only_after_its_frame_was_let_go_does_not_make_that_frame_missed(world):
    """The frame is the new document's own: Chrome attaches it again, and it is read then."""
    await _framed_and_gone(world, shown=False)
    await world.shows("page", "PAGE", OUTER)
    await world.frame("again", SITE)
    await world.shows("again", "F", SITE, parent="PAGE")
    await world.answer()
    assert await world.recorded() == ((KEY,), True)


async def test_a_note_goes_with_its_tab_with_the_record_and_with_the_connection(world):
    for name in ("one", "two"):
        await tab(world, name)
        await world.shows(name, name.upper(), SITE)
    await world.tells("Target.detachedFromTarget", sessionId="one")
    assert world.watch.tabs.of(DOMAIN) == {"TWO"}
    world.watch._changed(frozenset({"b.org"}))
    assert world.watch.tabs.of(DOMAIN) == set()
    world.watch._changed(frozenset({DOMAIN}))
    await world.shows("two", "TWO", SITE)
    assert world.watch.tabs.of(DOMAIN) == {"TWO"}
    world.watch.lost()
    assert world.watch.tabs.of(DOMAIN) == set()
    await world.watch.written(DOMAIN)
    assert records.frames(world.profile, DOMAIN)[1] is False  # so every tab forgets


async def test_the_site_shown_in_a_tab_that_is_not_known_makes_it_unknown_which(world):
    await tab(world, "one")
    await world.shows("one", "ONE", SITE)
    await world.shows("nobody", "F", SITE)
    assert world.watch.tabs.of(DOMAIN) is None


async def test_neither_a_tab_nor_an_address_reaches_a_log(world, chrome, caplog):
    caplog.set_level(logging.DEBUG)
    await tab(world, "one")
    await world.shows("one", "ONE", f"{SITE}/account")
    chrome(TabsCdp(ONE=[f"{SITE}/account", OUTER]))
    await browser_site_clear.clear("ws://test", SITE, tabs=noted("ONE"))
    assert not any(word in caplog.text for word in ("ONE", "account", "outer.org"))


# Which tabs a clear is told of


@pytest.mark.parametrize(("missed", "listed", "expected"), [
    (False, True, {"ONE"}), (False, False, {"ONE"}), (True, True, None), (True, False, None),
], ids=["watched", "watched, Chrome's list not read", "missed one", "missed one, list not read"])
async def test_the_watch_alone_decides_whether_the_tabs_are_known(world, monkeypatch, missed, listed, expected):
    """Chrome's list being read in full says nothing of which tab showed the site."""
    await tab(world, "one")
    await world.shows("one", "ONE", SITE)
    await world.answer(key=f"{SITE}/")
    if missed:
        records.frame_missed(world.profile, DOMAIN)
    records.end(world.profile, SITE)
    told = []

    async def clear(_endpoint, _site, *, tabs, **_options):
        told.append(await tabs())
        return listed
    monkeypatch.setattr(browser_site_clear, "clear", clear)
    item = runtime(world.profile)
    item.chrome.frames = world.watch
    await cleanup.clear_running(owner(item), world.profile, DOMAIN, "revoked")
    assert told == [expected]


async def test_a_key_still_unanswered_makes_it_unknown_which_tabs(world, monkeypatch):
    await tab(world, "one")
    await world.shows("one", "ONE", SITE)
    item = runtime(world.profile)
    item.chrome.frames = world.watch
    assert await cleanup._tabs_shown(item, world.profile, DOMAIN) is None


async def test_the_tabs_stay_known_when_the_connection_ends_as_the_record_is_read(world, monkeypatch):
    await tab(world, "one")
    await world.shows("one", "ONE", SITE)
    await world.answer(key=f"{SITE}/")
    item = runtime(world.profile)
    item.chrome.frames = world.watch
    read, loop = records.frames, asyncio.get_running_loop()

    def then_lost(*args):
        answer = read(*args)
        loop.call_soon_threadsafe(world.watch.lost)
        return answer
    monkeypatch.setattr(records, "frames", then_lost)
    assert await cleanup._tabs_shown(item, world.profile, DOMAIN) == {"ONE"}


async def test_a_clear_at_launch_is_told_no_tabs_so_every_one_forgets(profile, monkeypatch):
    records.end(profile, SITE)
    given = []

    async def clear(_endpoint, _site, **options):
        given.append(options)
    monkeypatch.setattr(browser_site_clear, "clear", clear)
    await cleanup.recover_launch(runtime(profile))
    assert given == [{}]
