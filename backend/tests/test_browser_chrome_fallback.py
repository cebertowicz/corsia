"""An installed Chrome that fails its signature check costs one session its sign-ins, never the saved profile (#3965)."""
import asyncio
import logging
import subprocess
import threading
from types import SimpleNamespace

import pytest

from host_access import browser_cli, browser_download, browser_executables, browser_grant_cleanup as cleanup
from host_access import browser_agent_verbs, browser_chrome_choice, browser_grant_records as records, browser_identity as identity, browser_launch
from tests.browser_process_fixture import synthetic_browser  # noqa: F401

MISSED = "Saved sign-in wasn't used this time"


@pytest.fixture
def chromes(monkeypatch, tmp_path):
    """An installed Chrome, a private download, and a check that fails while ``failing`` names a cause."""
    state = {"installed": tmp_path / "Installed Chrome", "download": tmp_path / "Private Chrome", "failing": None, "checks": [],
             "hold": None}
    for name in ("installed", "download"):
        state[name].touch()

    def trusted(path):
        state["checks"].append(path)
        if state["hold"] is not None:
            assert state["hold"].wait(20)
        if state["failing"] is not None:
            raise identity.BrowserIdentityError("fixture check failed") from state["failing"]
        return path

    async def install(_native, _socket_dir):
        return str(state["download"])

    monkeypatch.setattr(browser_executables, "trusted_chrome", trusted)
    monkeypatch.setattr(browser_download, "install", install)
    monkeypatch.setattr(browser_download, "is_private_download", lambda path: path == str(state["download"]))
    monkeypatch.setattr(browser_cli, "chrome_executable", lambda: (str(state["installed"]), "system"))
    monkeypatch.setattr(browser_launch, "chrome_major", lambda chrome: "159" if chrome == str(state["installed"]) else "152")
    monkeypatch.setattr(browser_launch, "_owner_key", lambda _thread: "fixture-owner")
    return state


@pytest.fixture
def grant_records(monkeypatch):
    rows = (records._states, records._grants, records._generation, records._fences)
    for row in rows:
        row.clear()
    outcomes = []
    monkeypatch.setattr(cleanup, "emit_product_event", lambda *_args, **kwargs: outcomes.append(kwargs["properties"]["outcome"]))
    yield outcomes
    records._path(str(browser_launch.profile_dir("a"))).unlink(missing_ok=True)
    for row in rows:
        row.clear()


def _timeout():
    return subprocess.TimeoutExpired("codesign", 30)


def _on_saved_profile(argv):
    return f"--user-data-dir={browser_launch.profile_dir('a')}" in argv


async def test_a_failed_check_starts_the_download_on_a_throwaway_profile_and_says_so(synthetic_browser, chromes, caplog):
    fake = synthetic_browser
    chromes["failing"] = _timeout()
    with caplog.at_level(logging.WARNING, logger="host_access"):
        rendered = await fake.owner.run("a", ["open", "about:blank"])
    assert fake.chrome_calls[0][0] == str(chromes["download"]) and not _on_saved_profile(fake.chrome_calls[0])
    assert MISSED in rendered
    record = fake.owner._sessions["a"].record
    assert record.profile is None and record.copy_of is None
    warned = [entry.getMessage() for entry in caplog.records if "signature check" in entry.getMessage()]
    assert warned == ["installed Chrome failed its signature check (TimeoutExpired); using the private download"]
    await fake.owner.shutdown()


async def test_only_the_session_whose_check_failed_starts_signed_out(synthetic_browser, chromes):
    fake = synthetic_browser
    chromes["failing"] = _timeout()
    await fake.owner.run("a", ["open", "about:blank"])
    chromes["failing"] = None
    await fake.owner.run("a", ["snapshot"])  # A running session keeps its browser: no new check, no new launch.
    assert len(chromes["checks"]) == 1 and len(fake.chrome_calls) == 1
    # The saved profile's launch reads each running browser's process, which the synthetic Chrome doesn't have.
    fake.owner._sessions["a"].chrome.closed, fake.owner._sessions["a"].chrome.process = False, SimpleNamespace(pid=0)
    rendered = await fake.owner.run("b", ["open", "about:blank"])
    assert fake.chrome_calls[1][0] == str(chromes["installed"]) and _on_saved_profile(fake.chrome_calls[1])
    assert any("Chrome/159." in arg for arg in fake.chrome_calls[1])  # Its own user agent, not the download's.
    assert MISSED not in rendered
    await fake.owner.run("c", ["open", "about:blank"])
    assert len(chromes["checks"]) == 2  # A Chrome that passed stays pinned.
    await fake.owner.shutdown()


async def test_while_the_check_keeps_failing_no_session_opens_the_saved_profile(synthetic_browser, chromes):
    fake = synthetic_browser
    chromes["failing"] = _timeout()
    for thread in ("a", "b"):
        assert MISSED in await fake.owner.run(thread, ["open", "about:blank"])
    assert len(fake.chrome_calls) == 2 and not any(map(_on_saved_profile, fake.chrome_calls))
    assert fake.owner._sessions["b"].record.copy_of is None  # Nothing to copy: the other holds no saved sign-in.
    await fake.owner.shutdown()


async def test_a_session_started_again_after_its_stand_in_exited_checks_the_installed_chrome(synthetic_browser, chromes):
    fake = synthetic_browser
    chromes["failing"] = _timeout()
    await fake.owner.run("a", ["open", "about:blank"])
    chromes["failing"] = None
    fake.owner._sessions["a"].chrome.exited = True
    rendered = await fake.owner.run("a", ["open", "about:blank"])
    assert "started again" in rendered and MISSED not in rendered
    assert len(chromes["checks"]) == 2
    assert fake.chrome_calls[1][0] == str(chromes["installed"]) and _on_saved_profile(fake.chrome_calls[1])
    await fake.owner.shutdown()


async def test_a_running_browser_answers_while_sessions_opening_share_one_check(synthetic_browser, chromes, monkeypatch):
    fake = synthetic_browser
    chromes["failing"] = _timeout()
    await fake.owner.run("a", ["open", "about:blank"])
    chromes["hold"] = threading.Event()
    joined, join = [], browser_chrome_choice.for_new_session

    async def counted(owner):
        joined.append(owner)
        return await join(owner)

    monkeypatch.setattr(browser_chrome_choice, "for_new_session", counted)
    opening = [asyncio.create_task(fake.owner.run(thread, ["open", "about:blank"])) for thread in ("b", "c", "d")]
    try:
        async with asyncio.timeout(10):
            # A session that comes after the check ends starts its own, so all three must be waiting on this one.
            while len(chromes["checks"]) < 2 or len(joined) < 3:
                await asyncio.sleep(0.01)
            await fake.owner.run("a", ["snapshot"])
            assert not await fake.owner.has_session("b")
        opening[0].cancel()  # One session giving up doesn't end the check the others wait for.
        with pytest.raises(asyncio.CancelledError):
            await opening[0]
        assert not opening[1].done() and not opening[2].done()
    finally:
        chromes["hold"].set()
    assert all(MISSED in rendered for rendered in await asyncio.gather(*opening[1:]))
    assert len(chromes["checks"]) == 2 and len(fake.chrome_calls) == 3
    await fake.owner.shutdown()


async def test_a_fallback_session_keeps_a_saved_sign_ins_limits_for_its_whole_life(synthetic_browser, chromes):
    fake = synthetic_browser
    chromes["failing"] = _timeout()
    await fake.owner.run("a", ["open", "about:blank"])
    chromes["failing"] = None  # The installed Chrome is found sound again; this session still runs the stand-in.
    assert await browser_chrome_choice.for_new_session(fake.owner) is False
    ran = len(fake.calls)
    with pytest.raises(cleanup.BrowserSessionError) as refused:
        await fake.owner.run("a", ["eval", "document.title"])
    assert str(refused.value) == browser_agent_verbs.EVAL_REFUSAL and len(fake.calls) == ran
    assert await fake.owner.run("a", ["press", "Enter"]) == browser_agent_verbs.ACKNOWLEDGED
    await fake.owner.shutdown()


async def test_a_fallback_for_a_thread_with_no_known_owner_stands_in_for_nothing(synthetic_browser, chromes, monkeypatch):
    fake = synthetic_browser
    chromes["failing"] = _timeout()
    monkeypatch.setattr(browser_launch, "_owner_key", lambda _thread: None)
    await fake.owner.run("a", ["open", "about:blank"])
    assert await fake.owner.run("a", ["eval", "1+1"]) == "ok"  # As in any session with no saved profile.
    await fake.owner.shutdown()


@pytest.mark.parametrize("home_download", [True, False])
async def test_with_no_chrome_installed_the_private_download_keeps_the_saved_profile(
        synthetic_browser, chromes, monkeypatch, tmp_path, home_download):
    """Every browser there is a download, so a failed check never changes which kind opens the profile."""
    fake = synthetic_browser
    chromes["failing"] = _timeout()
    monkeypatch.setattr(browser_cli, "chrome_executable", lambda: (None, "default"))
    monkeypatch.setattr(browser_cli, "downloaded_chrome_executable", lambda: str(tmp_path / "home") if home_download else None)
    rendered = await fake.owner.run("a", ["open", "about:blank"])
    assert fake.chrome_calls[0][0] == str(chromes["download"]) and _on_saved_profile(fake.chrome_calls[0])
    assert MISSED not in rendered
    await fake.owner.shutdown()


async def test_a_grant_ending_clears_the_fallback_browser_and_leaves_the_saved_profile_owed(
        synthetic_browser, chromes, grant_records, monkeypatch):
    fake = synthetic_browser
    chromes["failing"] = _timeout()
    await fake.owner.run("a", ["open", "about:blank"])
    saved, runtime = str(browser_launch.profile_dir("a")), fake.owner._sessions["a"]
    assert runtime.record.site_profile == saved and fake.site_profiles == [saved]
    records.arm(saved, "https://example.com")
    records.end(saved, "https://example.com")
    cleared = []

    async def clear(endpoint, site, *, ask_chrome):
        assert ask_chrome
        with pytest.raises(cleanup.BrowserSessionError):
            cleanup.require_unfenced(runtime)
        cleared.append((endpoint, site))

    monkeypatch.setattr(cleanup.browser_site_clear, "clear", clear)
    await cleanup.clear_running(fake.owner, saved, "example.com", "revoked")
    assert cleared == [(runtime.chrome.endpoint, "https://example.com")]
    assert not records.fenced(saved)
    # The saved profile wasn't open, so its own sign-in there is still to be cleared, at its next launch.
    assert "example.com" in records.pending(saved) and grant_records == ["deferred"]
    await fake.owner.shutdown()
