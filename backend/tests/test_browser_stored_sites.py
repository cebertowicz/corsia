"""A site clear reads Chrome's own list of what it holds for the site, deletes that, and says whether it could."""
import asyncio
import json
import logging
from types import SimpleNamespace

import pytest

from host_access import browser_cdp, browser_grant_cleanup as cleanup, browser_grant_records as records
from host_access import browser_site_clear, browser_stored_sites
from host_access.browser_cdp_targets import SETTINGS_PAGE
from host_access.browser_session_state import BrowserSessionError
from tests.test_browser_grant_cleanup import outcomes, owner, reset_records, runtime  # noqa: F401  reset_records is a fixture
from tests.test_browser_site_clear_frames import KEY, SITE, FramedCdp, refused

pytestmark = pytest.mark.asyncio
OWN, FRAMED = "https://login.example.com", {"framed": True, "around": "outer.org"}
LOAD = browser_stored_sites._LOAD_DATABASES
LIST = browser_stored_sites._LIST.replace("DOMAIN", '"example.com"')
LISTED = {"https://login.example.com/^0http://outer.org", "https://login.example.com/^0https://outer.org"}


def row(origin=OWN + "/", framed=False, around="example.com"):
    return {"origin": origin, "framed": framed, "around": around}


class ListingCdp(FramedCdp):
    """FramedCdp whose settings page answers with ``rows``: a list, or an exception to raise. None never finishes loading.
    ``databases`` is its answer to the question that comes first, or an exception to raise."""

    def __init__(self, rows=(), databases=None):
        super().__init__()
        self.databases = databases or {"result": {"value": None}}
        self.rows, self.silent = rows if rows is None or isinstance(rows, Exception) else list(rows), set()

    async def call_in(self, session, method, **params):
        if {params.get("storageKey"), params.get("url"), params.get("expression")} & self.silent:
            await asyncio.Event().wait()
        return await super().call_in(session, method, **params)

    async def _answer(self, session, method, **params):
        if method == "Target.createTarget" and params["url"] == SETTINGS_PAGE:
            self.calls.append((method, params))
            self.pages.append({"type": "page", "targetId": "settings", "url": SETTINGS_PAGE})
            return {"targetId": "settings"}
        if method == "Runtime.evaluate" and session == "settings":
            self.calls.append((method, params))
            if params["expression"] == "location.protocol":
                return {"result": {"value": "about:" if self.rows is None else "chrome:"}}
            if params["expression"] == LOAD:
                if isinstance(self.databases, Exception):
                    raise self.databases
                return self.databases
            if isinstance(self.rows, Exception):
                raise self.rows
            return self.rows if isinstance(self.rows, dict) else {"result": {"value": self.rows}}
        return await super()._answer(session, method, **params)

    def open(self):
        return "settings" in {page["targetId"] for page in self.pages}

    def deleted(self, what="storageKey"):
        return [params[what] for method, params in self.calls if method.startswith("Storage.clearData") and what in params]


@pytest.fixture
def chrome(monkeypatch):
    def use(cdp):
        monkeypatch.setattr(browser_site_clear.browser_cdp, "CdpClient", lambda *_a, **_kw: cdp)
        return cdp
    monkeypatch.setattr(browser_site_clear.browser_cdp, "BROWSER_CALL_TIMEOUT", 0.2)
    return use


async def test_what_chrome_lists_is_deleted_and_the_page_is_gone_first(chrome):
    cdp = chrome(ListingCdp([row(**FRAMED), row("https://deep.example.com:8443/"), row(framed=True)]))
    assert await browser_site_clear.clear("ws://test", SITE, recorded_keys=(KEY,), ask_chrome=True) is True
    # Inside a page of its own site the key has another form, and only a page with the other scheme has the usual one.
    assert set(cdp.deleted()) == {KEY, *LISTED, f"{OWN}/^31", f"{OWN}/^0http://example.com"}
    assert "https://deep.example.com:8443" in cdp.deleted("origin")
    methods = [method for method, _params in cdp.calls]
    made = cdp.calls.index(("Target.createTarget", {"url": SETTINGS_PAGE, "background": True}))
    closed = cdp.calls.index(("Target.closeTarget", {"targetId": "settings"}))
    assert made < closed < min(at for at, method in enumerate(methods) if method.startswith(("Storage.clearData", "Network.deleteC")))
    assert not cdp.open()


async def test_the_page_opens_only_once_nothing_of_the_site_is_left_open(chrome):
    cdp = chrome(ListingCdp([]))
    cdp.add("frame", "https://login.example.com/", KEY)

    def opened(params):
        if params["url"] == SETTINGS_PAGE:
            assert "shop" in cdp.closed() and "frame" not in {page["targetId"] for page in cdp.pages}
    cdp.before["Target.createTarget"] = opened
    assert await browser_site_clear.clear("ws://test", SITE, ask_chrome=True) is True


async def test_not_asked_the_clear_never_opens_the_page(chrome):
    cdp = chrome(ListingCdp([row(**FRAMED)]))
    assert await browser_site_clear.clear("ws://test", SITE) is False
    assert not cdp.deleted() and SETTINGS_PAGE not in str(cdp.calls)


@pytest.mark.parametrize("answer", [
    refused("gone wrong"), None, {"exceptionDetails": {"text": "about outer.org"}}, {"result": {"value": {"found": []}}},
    [{"origin": OWN, "around": "outer.org"}], [row(framed=True, around="")], [row(origin=None)], ["outer.org"],
], ids=["refused", "never opens", "script failed", "not a list", "no framed", "empty around", "no origin", "not an entry"])
async def test_a_list_that_cannot_be_read_leaves_the_rest_of_the_clear_and_says_so(chrome, caplog, answer):
    cdp = chrome(ListingCdp(answer))
    with caplog.at_level(logging.DEBUG):
        assert await browser_site_clear.clear("ws://test", SITE, recorded_keys=(KEY,), ask_chrome=True) is False
    assert cdp.deleted() == [KEY] and OWN in cdp.deleted("origin") and not cdp.open()
    assert "list of saved data could not be read" in caplog.text and "outer.org" not in caplog.text


@pytest.mark.parametrize("answer", [refused("gone wrong"), None, {"exceptionDetails": {"text": "about outer.org"}}],
                         ids=["refused", "never answers", "script failed"])
async def test_with_no_record_of_databases_the_rest_of_the_list_is_still_deleted(chrome, caplog, answer):
    cdp = chrome(ListingCdp([row(**FRAMED), row("https://deep.example.com/")], databases=answer))
    if answer is None:
        cdp.silent.add(LOAD)
    with caplog.at_level(logging.DEBUG):
        assert await browser_site_clear.clear("ws://test", SITE, ask_chrome=True) is False
    assert set(cdp.deleted()) == LISTED and "https://deep.example.com" in cdp.deleted("origin") and not cdp.open()
    assert "record of saved databases could not be loaded" in caplog.text and "outer.org" not in caplog.text


async def test_an_answer_about_databases_that_comes_too_late_changes_nothing(chrome, caplog):
    """On the real connection, where it arrives while the list is being waited for."""
    cdp, replies = browser_cdp.CdpClient("ws://test"), asyncio.Queue()

    async def send(message):
        asked = json.loads(message)
        if (expression := asked["params"]["expression"]) == LOAD:
            return
        if expression == LIST:
            late = {"id": asked["id"] - 1, "result": {"result": {"value": ["outer.org"]}}}
            replies.put_nowait(json.dumps(late))
        value = [row(**FRAMED)] if expression == LIST else "chrome:"
        replies.put_nowait(json.dumps({"id": asked["id"], "result": {"result": {"value": value}}}))
    cdp.socket = SimpleNamespace(send=send, recv=replies.get)
    with caplog.at_level(logging.DEBUG):
        stored = await browser_stored_sites.read(cdp, "s", "example.com")
    assert (stored.keys, stored.whole) == (LISTED, False) and replies.empty() and "outer.org" not in caplog.text


async def test_an_entry_with_no_site_around_it_is_left_out_and_the_rest_is_deleted(chrome):
    cdp = chrome(ListingCdp([{"origin": OWN, "framed": True}, row(**FRAMED), row("https://deep.example.com/")]))
    assert await browser_site_clear.clear("ws://test", SITE, ask_chrome=True) is False
    assert set(cdp.deleted()) == LISTED and "https://deep.example.com" in cdp.deleted("origin")


async def test_a_page_chrome_never_says_it_opened_fails_the_clear(chrome):
    cdp = chrome(ListingCdp([row(**FRAMED)]))
    cdp.silent.add(SETTINGS_PAGE)
    with pytest.raises(TimeoutError):
        await browser_site_clear.clear("ws://test", SITE, ask_chrome=True)
    assert not cdp.deleted() and not cdp.deleted("origin")


async def test_a_chrome_that_refuses_the_page_is_cleared_without_it(chrome):
    cdp = chrome(ListingCdp([]))

    def no(params):
        if params["url"] == SETTINGS_PAGE:
            raise refused("no such page")
    cdp.before["Target.createTarget"] = no
    assert await browser_site_clear.clear("ws://test", SITE, recorded_keys=(KEY,), ask_chrome=True) is False
    assert cdp.deleted() == [KEY]


@pytest.mark.parametrize("rows", [[row(**FRAMED)], refused("gone wrong")], ids=["read", "not read"])
async def test_a_page_that_will_not_close_fails_the_clear(chrome, rows):
    cdp = chrome(ListingCdp(rows))
    cdp.remove = lambda _target: None
    cdp.close_success = False
    with pytest.raises(RuntimeError, match="target close was not confirmed"):
        await browser_site_clear.clear("ws://test", SITE, ask_chrome=True)
    assert not cdp.deleted() and not cdp.deleted("origin")


async def test_a_host_under_a_public_suffix_is_another_site(chrome):
    cdp = chrome(ListingCdp([row("https://someone.github.io/", **FRAMED), row("https://someone.github.io/")]))
    assert await browser_site_clear.clear("ws://test", "https://github.io", ask_chrome=True) is True
    assert not cdp.deleted() and "https://someone.github.io" not in cdp.deleted("origin")


async def test_a_key_chrome_does_not_know_is_passed_over_and_said(chrome):
    cdp = chrome(ListingCdp([row(**FRAMED)]))
    first, second = sorted(LISTED)

    def answer(params):
        if params["storageKey"] == first:
            raise refused(browser_site_clear.NO_SUCH_KEY)
    cdp.before["Storage.clearDataForStorageKey"] = answer
    assert await browser_site_clear.clear("ws://test", SITE, ask_chrome=True) is False
    assert cdp.deleted() == [second]


@pytest.mark.parametrize("recorded", [False, True])
async def test_any_other_refusal_of_a_delete_fails_the_clear(chrome, recorded):
    cdp = chrome(ListingCdp([] if recorded else [row(**FRAMED)]))

    def answer(_params):
        raise refused(browser_site_clear.NO_SUCH_KEY if recorded else "something else")
    cdp.before["Storage.clearDataForStorageKey"] = answer
    with pytest.raises(browser_site_clear.CdpCallError):
        await browser_site_clear.clear("ws://test", SITE, recorded_keys=(KEY,) if recorded else (), ask_chrome=True)


async def test_the_domain_is_a_string_in_the_page_whatever_it_holds():
    ran = []

    async def call_in(_session, _method, *, expression, **_params):
        ran.append(expression)
        return {"result": {"value": "chrome:" if expression == "location.protocol" else []}}
    await browser_stored_sites.read(SimpleNamespace(call_in=call_in), "s", 'a"+alert(1)+"')
    assert json.dumps('a"+alert(1)+"') in ran[-1] and "DOMAIN" not in ran[-1]


async def _clear(how, item, profile):
    if how == "running":
        parent = owner(item)
        await cleanup.clear_running(parent, profile, "example.com", "revoked")
        return parent
    await cleanup.recover_launch(item)


@pytest.mark.parametrize("how", ["running", "at launch"])
@pytest.mark.parametrize(("window", "listed", "seen", "said"), [
    (False, True, False, "watched"), (False, False, True, "partly_watched"), (True, True, False, "partly_watched"), (True, True, True, "partly_watched"),
], ids=["hidden, read", "hidden, not read", "shown", "shown, all seen since it was recorded"])
async def test_only_a_hidden_browser_is_asked_and_its_answer_is_what_the_clear_reports(
        tmp_path, monkeypatch, reset_records, how, window, listed, seen, said):  # noqa: F811
    profile, asked = str(tmp_path / "profile"), []
    if seen:
        records.arm(profile, OWN)
    records.end(profile, OWN)

    async def clear(_endpoint, _site, **options):
        asked.append(options.get("ask_chrome", False))
        return listed
    monkeypatch.setattr(cleanup.browser_site_clear, "clear", clear)
    monkeypatch.setattr(cleanup, "_frames_written", _yes)
    monkeypatch.setattr(records, "frames", lambda _profile, _domain: ((), seen))
    item = runtime(profile)
    item.record.show_window = window
    await _clear(how, item, profile)
    assert asked == [not window]
    assert outcomes(reset_records) == ["cleared"] and reset_records[0][1]["properties"]["frames"] == said


async def _yes(_runtime, _domain):
    return True


async def test_a_frame_the_watch_could_not_read_during_the_clear_is_said_though_the_list_was_read(
        tmp_path, monkeypatch, reset_records):  # noqa: F811
    profile = str(tmp_path / "profile")
    records.arm(profile, OWN)
    records.end(profile, OWN)

    async def clear(_endpoint, _site, **_options):
        return True

    async def unread(_runtime, _domain):
        return False
    monkeypatch.setattr(cleanup.browser_site_clear, "clear", clear)
    monkeypatch.setattr(cleanup, "_frames_written", unread)
    item = runtime(profile)
    item.record.show_window = False
    await _clear("running", item, profile)
    assert outcomes(reset_records) == ["cleared"] and reset_records[0][1]["properties"]["frames"] == "partly_watched"


async def test_while_the_page_gives_no_answer_agents_stay_out_and_then_it_is_closed(tmp_path, chrome, reset_records):  # noqa: F811
    profile, waited = str(tmp_path / "profile"), []
    records.end(profile, OWN)
    item = runtime(profile)
    item.record.show_window = False
    cdp = chrome(ListingCdp([row(**FRAMED)]))
    cdp.silent |= {LOAD, LIST}
    answer = cdp.call_in

    async def call_in(session, method, **params):
        try:
            return await answer(session, method, **params)
        except asyncio.CancelledError:  # its time is up
            waited.append(params["expression"])
            assert cdp.open() and item.action_lock.locked() and item.command_lock.locked()
            with pytest.raises(BrowserSessionError, match="browser session unavailable"):
                cleanup.require_unfenced(item)
            raise
    cdp.call_in = call_in
    await _clear("running", item, profile)
    assert waited == [LOAD, LIST] and not cdp.open() and not cdp.deleted() and OWN in cdp.deleted("origin")
    assert outcomes(reset_records) == ["cleared"] and reset_records[0][1]["properties"]["frames"] == "partly_watched"
    cleanup.require_unfenced(item)


@pytest.mark.parametrize("how", ["running", "at launch"])
async def test_a_listed_delete_that_never_answers_fails_the_clear_and_the_next_one_finishes(
        tmp_path, chrome, reset_records, how):  # noqa: F811
    profile, stuck = str(tmp_path / "profile"), sorted(LISTED)[0]
    records.end(profile, OWN)
    item = runtime(profile)
    item.record.show_window = False
    cdp = chrome(ListingCdp([row(**FRAMED)]))
    cdp.silent.add(stuck)

    def opened(params):  # while the page is open, every command waits for these locks, and an agent's is refused
        if how == "running" and params["url"] == SETTINGS_PAGE:
            assert records.fenced(profile) and item.action_lock.locked() and item.command_lock.locked()
    cdp.before["Target.createTarget"] = opened
    if how == "running":
        parent = await _clear(how, item, profile)
        parent._close_one.assert_awaited_once()
        assert outcomes(reset_records) == ["clear_failed", "browser_closed"]
    else:
        with pytest.raises(cleanup.PendingClearError):
            await _clear(how, item, profile)
        assert outcomes(reset_records) == ["clear_failed"]
    assert "example.com" in records.pending(profile) and stuck not in cdp.deleted() and not cdp.open()
    cdp.silent.clear()
    cdp.before.clear()  # the launch that finishes it comes before any command, so it needs no fence
    reset_records.clear()
    await cleanup.recover_launch(item)
    assert stuck in cdp.deleted() and not records.pending(profile) and outcomes(reset_records) == ["cleared"]
