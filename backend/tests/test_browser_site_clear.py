"""Site clearing preserves unrelated cookies and refuses incomplete clears."""
import asyncio

import pytest

from host_access import browser_site_clear
from host_access.browser_session_state import CdpCallError


@pytest.fixture(autouse=True)
def no_wait(monkeypatch):
    monkeypatch.setattr(browser_site_clear, "DELETE_WAIT", 0)


class FakeCdp:
    def __init__(self, *_args, **_kwargs):
        self.cookies = [
            {"name": "sid", "value": "one", "domain": ".example.com", "path": "/"},
            {"name": "sid", "value": "two", "domain": ".other.com", "path": "/"},
        ]
        self.calls = []
        self.sessions = []
        self.attached = []
        self.reappear = False
        self.fail_method = None
        self.close_success = True
        self.workers = {"https://login.example.com", "https://other.org"}
        self.pages = [{"type": "page", "targetId": "p", "url": "https://app.example.com:443/"}]
        self.contexts: list[str] = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return None

    async def call_in(self, session, method, **params):
        self.calls.append((method, params))
        self.sessions.append((method, session))
        if method == self.fail_method:
            raise ConnectionError("connection lost")
        if method == "Storage.getCookies":
            return {"cookies": list(self.cookies)}
        if method == "Target.getTargets":
            return {"targetInfos": list(self.pages)}
        if method == "Target.getBrowserContexts":
            return {"browserContextIds": list(self.contexts)}
        if method == "Target.attachToTarget":
            return {"sessionId": params["targetId"]}
        if method == "Page.getFrameTree":
            url = next(page["url"] for page in self.pages if page["targetId"] == session)
            return {"frameTree": {"frame": {"url": url}}}
        if method == "Page.getNavigationHistory":  # a tab that has been nowhere else
            return {"currentIndex": 0, "entries": [{"id": 1, "url": page["url"]} for page in self.pages if page["targetId"] == session]}
        if method == "Storage.getStorageKeyForFrame":  # a blank page no site opened
            raise CdpCallError("This page couldn't be checked", browser_site_clear.NO_STORAGE)
        if method == "Runtime.evaluate":  # a worker closing itself
            return {"result": {"description": browser_site_clear.CHROMES_CLOSE}}
        if method == "Target.closeTarget":
            if self.close_success:
                self.pages = [page for page in self.pages if page["targetId"] != params["targetId"]]
            return {"success": self.close_success}
        if method == "Target.createTarget":
            self.pages.append({"type": "page", "targetId": "blank", "url": params["url"]})
            return {"targetId": "blank"}
        if method == "Storage.clearDataForOrigin" and params.get("storageTypes") == "all":
            self.workers.discard(params.get("origin"))
        if method == "Network.deleteCookies":
            self.cookies = [row for row in self.cookies if row["domain"] != params["domain"]]
            if self.reappear:
                self.cookies.append({"name": "sid", "value": "again", "domain": ".example.com", "path": "/"})
        return {}


@pytest.mark.asyncio
async def test_clear_site_and_keep_unrelated_cookie(monkeypatch):
    fake = FakeCdp()
    monkeypatch.setattr(browser_site_clear.browser_cdp, "CdpClient", lambda *_a, **_kw: fake)
    await browser_site_clear.clear("ws://test", "https://login.example.com")
    assert [row["domain"] for row in fake.cookies] == [".other.com"]
    assert fake.workers == {"https://other.org"}
    calls = [(method, args.get("origin")) for method, args in fake.calls if method == "Storage.clearDataForOrigin"]
    assert ("Storage.clearDataForOrigin", "https://app.example.com:443") in calls
    assert ("Storage.clearDataForOrigin", "https://login.example.com") in calls
    assert all(args.get("storageTypes") == "all" for method, args in fake.calls if method == "Storage.clearDataForOrigin")
    # Every page showed the site, so the clear opens a page before closing them and leaves it open as the tab.
    assert fake.calls.index(("Target.createTarget", {"url": "about:blank"})) < fake.calls.index(
        ("Target.closeTarget", {"targetId": "p"}))
    assert ("Target.closeTarget", {"targetId": "blank"}) not in fake.calls
    assert ("Network.enable", "blank") in fake.sessions
    assert all(session == "blank" for method, session in fake.sessions
               if method in {"Storage.clearDataForOrigin", "Network.deleteCookies"})


@pytest.mark.asyncio
async def test_recorded_closed_origin_is_cleared(monkeypatch):
    fake = FakeCdp()
    monkeypatch.setattr(browser_site_clear.browser_cdp, "CdpClient", lambda *_a, **_kw: fake)
    await browser_site_clear.clear("ws://test", "https://example.com",
                                   recorded_origins=("https://closed.example.com:8443",))
    assert ("Storage.clearDataForOrigin", {"origin": "https://closed.example.com:8443",
                                          "storageTypes": "all"}) in fake.calls


@pytest.mark.asyncio
async def test_a_recorded_storage_key_is_cleared_and_its_failure_fails_the_clear(monkeypatch):
    fake, key = FakeCdp(), "https://example.com/^0https://outer.org"
    monkeypatch.setattr(browser_site_clear.browser_cdp, "CdpClient", lambda *_a, **_kw: fake)
    await browser_site_clear.clear("ws://test", "https://example.com", recorded_keys=(key,))
    assert ("Storage.clearDataForStorageKey", {"storageKey": key, "storageTypes": "all"}) in fake.calls

    call = browser_site_clear._call

    async def refused(cdp, method, **params):
        if method == "Storage.clearDataForStorageKey":
            raise browser_site_clear.CdpCallError(method, "refused")
        return await call(cdp, method, **params)

    monkeypatch.setattr(browser_site_clear, "_call", refused)
    with pytest.raises(browser_site_clear.CdpCallError):
        await browser_site_clear.clear("ws://test", "https://example.com", recorded_keys=(key,))


def test_inherited_frame_security_origin_is_included():
    tree = {"frame": {"url": "about:blank", "securityOrigin": "https://sub.example.com:8443"}}
    assert browser_site_clear._frames(tree, "example.com") == {"https://sub.example.com:8443"}


@pytest.mark.asyncio
async def test_target_close_must_be_confirmed(monkeypatch):
    fake = FakeCdp()
    fake.close_success = False
    monkeypatch.setattr(browser_site_clear.browser_cdp, "CdpClient", lambda *_a, **_kw: fake)
    with pytest.raises(RuntimeError, match="target close"):
        await browser_site_clear.clear("ws://test", "https://example.com")


@pytest.mark.asyncio
async def test_clear_opens_and_closes_no_page_while_another_stays_open(monkeypatch):
    """#3776: a page the clear opened and closed again could close under the agent's daemon while it attaches."""
    fake = FakeCdp()
    fake.pages.append({"type": "page", "targetId": "q", "url": "https://other.org/"})
    monkeypatch.setattr(browser_site_clear.browser_cdp, "CdpClient", lambda *_a, **_kw: fake)
    await browser_site_clear.clear("ws://test", "https://login.example.com")
    assert not [args for method, args in fake.calls if method == "Target.createTarget"]
    assert [args for method, args in fake.calls if method == "Target.closeTarget"] == [{"targetId": "p"}]
    assert all(session == "q" for method, session in fake.sessions
               if method in {"Network.enable", "Storage.clearDataForOrigin", "Network.deleteCookies"})
    assert [row["domain"] for row in fake.cookies] == [".other.com"]


@pytest.mark.asyncio
async def test_a_page_in_a_created_context_does_not_carry_the_clear(monkeypatch):
    """Storage cleared from a page in another browser context would clear that context, not the default one."""
    fake = FakeCdp()
    fake.pages.append({"type": "page", "targetId": "q", "url": "https://other.org/", "browserContextId": "ctx"})
    fake.contexts = ["ctx"]
    monkeypatch.setattr(browser_site_clear.browser_cdp, "CdpClient", lambda *_a, **_kw: fake)
    await browser_site_clear.clear("ws://test", "https://login.example.com")
    assert ("Target.createTarget", {"url": "about:blank"}) in fake.calls
    assert all(session == "blank" for method, session in fake.sessions
               if method in {"Network.enable", "Storage.clearDataForOrigin", "Network.deleteCookies"})


@pytest.mark.asyncio
async def test_cookie_return_after_clear_is_failure(monkeypatch):
    fake = FakeCdp()
    fake.reappear = True
    monkeypatch.setattr(browser_site_clear.browser_cdp, "CdpClient", lambda *_a, **_kw: fake)
    with pytest.raises(RuntimeError, match="remain"):
        await browser_site_clear.clear("ws://test", "https://example.com")


@pytest.mark.asyncio
async def test_lost_connection_mid_clear_fails(monkeypatch):
    fake = FakeCdp()
    fake.fail_method = "Storage.clearDataForOrigin"
    monkeypatch.setattr(browser_site_clear.browser_cdp, "CdpClient", lambda *_a, **_kw: fake)
    with pytest.raises(ConnectionError):
        await browser_site_clear.clear("ws://test", "https://example.com")


@pytest.mark.asyncio
async def test_a_callers_limit_holds_while_every_answer_is_ready():
    """A caller's own limit still ends the wait when an answer arrives just as that limit runs out."""
    waiting = True

    async def ask():
        while waiting:
            await browser_site_clear._call(FakeCdp(), "Target.getTargets")
            await asyncio.sleep(0)

    for _ in range(40):
        task = asyncio.create_task(asyncio.wait_for(ask(), 0.002))
        ended, _ = await asyncio.wait({task}, timeout=1)
        waiting = bool(ended)  # lets a task that lost its limit finish
        with pytest.raises(asyncio.TimeoutError):
            await task
