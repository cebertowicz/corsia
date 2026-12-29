"""A site clear fences agents on its holders, retains incomplete work, and fails closed on any error."""
import asyncio
import contextlib
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from websockets.exceptions import ConnectionClosedError
from websockets.frames import Close

from host_access import browser_grant_cleanup as cleanup, browser_grant_copy, browser_grant_records as records
from host_access import browser_copy_state, browser_session_launch as launch


@pytest.fixture(autouse=True)
def reset_records(monkeypatch):
    for rows in (records._states, records._grants, records._generation, records._fences):
        rows.clear()
    events = []
    monkeypatch.setattr(cleanup, "emit_product_event", lambda *args, **kwargs: events.append((args, kwargs)))
    yield events
    for rows in (records._states, records._grants, records._generation, records._fences):
        rows.clear()


def outcomes(events):
    assert all(args == ("browser_signout", "site_clear") and set(kwargs) == {"properties"}
               and set(kwargs["properties"]) - {"frames"} == {"outcome", "cause"} for args, kwargs in events)
    return [kwargs["properties"]["outcome"] for _args, kwargs in events]


def runtime(profile):
    return SimpleNamespace(record=SimpleNamespace(profile=profile, site_profile=profile, copy_of=None, thread_id="thread", show_window=True,
                                                  binding=None),
                           action_lock=asyncio.Lock(), command_lock=asyncio.Lock(), attempt=None, leftover=False,
                           chrome=SimpleNamespace(endpoint="ws://test", closed=False, frames=None))


def owner(item):
    result = SimpleNamespace(_owner_lock=asyncio.Lock(), _grant_cleanup_lock=asyncio.Lock(), _sessions={"thread": item})
    result._close_one = AsyncMock(return_value=None)
    return result


@pytest.mark.asyncio
async def test_running_clear_fences_then_removes_record(tmp_path, monkeypatch, reset_records):
    profile = str(tmp_path / "profile")
    records.end(profile, "https://example.com")
    item = runtime(profile)
    parent = owner(item)
    async def clear(_endpoint, _site):
        assert records.fenced(profile)
        assert item.action_lock.locked() and item.command_lock.locked()
    monkeypatch.setattr(cleanup.browser_site_clear, "clear", clear)
    await cleanup.clear_running(parent, profile, "example.com", "revoked")
    assert not records.fenced(profile)
    assert not records.pending(profile)
    assert reset_records == [(("browser_signout", "site_clear"), {"properties": {"outcome": "cleared", "cause": "revoked",
                                                                              "frames": "partly_watched"}})]


@pytest.mark.asyncio
async def test_scope_and_timed_end_clear_once_and_second_job_is_a_noop(tmp_path, monkeypatch, reset_records):
    profile = str(tmp_path / 'profile')
    records.arm(profile, 'https://example.com')
    records.end(profile, 'https://example.com', counted=False)
    records.end(profile, 'https://example.com', counted=True)
    assert records._grants[(profile, 'example.com')] == 0
    clear = AsyncMock()
    monkeypatch.setattr(cleanup.browser_site_clear, 'clear', clear)
    parent = owner(runtime(profile))
    await cleanup.clear_running(parent, profile, 'example.com', 'scope_removed')
    await cleanup.clear_running(parent, profile, 'example.com', 'scope_removed')
    clear.assert_awaited_once_with('ws://test', 'https://example.com')
    assert not records.pending(profile) and not records.fenced(profile)
    assert outcomes(reset_records) == ['cleared']


@pytest.mark.asyncio
async def test_failed_clear_closes_and_keeps_journal(tmp_path, monkeypatch, reset_records):
    profile = str(tmp_path / "profile")
    records.end(profile, "https://example.com")
    item = runtime(profile)
    parent = owner(item)
    monkeypatch.setattr(cleanup.browser_site_clear, "clear", AsyncMock(side_effect=ConnectionError()))
    await cleanup.clear_running(parent, profile, "example.com", "expired")
    parent._close_one.assert_awaited_once()
    assert "example.com" in records.pending(profile)
    assert not records.fenced(profile)
    assert outcomes(reset_records) == ["clear_failed", "browser_closed"]


def _two_browsers(profile):
    """One browser on the saved profile and one on a copy of it, with an owner that runs both."""
    saved, copy = runtime(profile), runtime(profile)
    copy.record.profile, copy.record.copy_of, copy.chrome.endpoint = None, profile, "ws://copy"
    copy.chrome.temporary_profile = f"{profile}-copy"
    parent = owner(saved)
    parent._sessions["copy"] = copy
    return parent, saved, copy


@pytest.mark.asyncio
async def test_two_browsers_are_cleared_side_by_side(tmp_path, monkeypatch, reset_records):
    """So the wait inside each clear is spent once: neither clear here goes on before the other has begun."""
    profile = str(tmp_path / "profile")
    records.end(profile, "https://example.com")
    parent, _saved, _copy = _two_browsers(profile)
    both = asyncio.Barrier(2)

    async def clear(_endpoint, _site):
        async with asyncio.timeout(5):  # one after another never meets
            await both.wait()
    monkeypatch.setattr(cleanup.browser_site_clear, "clear", clear)
    await cleanup.clear_running(parent, profile, "example.com", "revoked")
    parent._close_one.assert_not_awaited()
    assert not records.pending(profile) and not records.fenced(profile)
    assert outcomes(reset_records) == ["cleared"]


@pytest.mark.asyncio
@pytest.mark.parametrize("confirmed", [True, False])
@pytest.mark.parametrize("failing", ["ws://test", "ws://copy"])
async def test_a_browser_whose_clear_fails_leaves_the_others_clear_to_finish(tmp_path, monkeypatch, reset_records, failing, confirmed):
    profile = str(tmp_path / "profile")
    records.end(profile, "https://example.com")
    parent, saved, copy = _two_browsers(profile)
    failed = saved if failing == "ws://test" else copy
    failed.leftover = not confirmed
    cleared = []

    async def clear(endpoint, _site):
        if endpoint == failing:
            raise ConnectionError
        await asyncio.sleep(0.05)  # still under way when the other browser is closed
        cleared.append(endpoint)
    monkeypatch.setattr(cleanup.browser_site_clear, "clear", clear)
    await cleanup.clear_running(parent, profile, "example.com", "revoked")
    assert cleared == [({"ws://test", "ws://copy"} - {failing}).pop()]
    parent._close_one.assert_awaited_once_with(failed)
    assert "example.com" in records.pending(profile)
    assert records.fenced(profile) is not confirmed  # a browser not confirmed closed keeps agents out
    assert outcomes(reset_records) == ["clear_failed"] + ["browser_closed"] * confirmed


@pytest.mark.asyncio
@pytest.mark.parametrize("open_still", [{"saved"}, {"copy"}, set()], ids=["saved-open", "copy-open", "both-closed"])
async def test_agents_stay_out_until_every_browser_whose_clear_failed_is_closed(tmp_path, monkeypatch, reset_records, open_still):
    profile = str(tmp_path / "profile")
    records.end(profile, "https://example.com")
    parent, saved, copy = _two_browsers(profile)
    saved.leftover, copy.leftover = "saved" in open_still, "copy" in open_still
    monkeypatch.setattr(cleanup.browser_site_clear, "clear", AsyncMock(side_effect=ConnectionError))
    await cleanup.clear_running(parent, profile, "example.com", "revoked")
    assert parent._close_one.await_count == 2
    assert "example.com" in records.pending(profile)
    assert records.fenced(profile) is bool(open_still)
    assert sorted(outcomes(reset_records)) == ["browser_closed"] * (2 - len(open_still)) + ["clear_failed"] * 2


@pytest.mark.asyncio
async def test_oversized_cookie_reply_retains_record_and_fence_when_close_unconfirmed(tmp_path, monkeypatch, reset_records):
    profile = str(tmp_path / "profile")
    records.end(profile, "https://example.com")
    item = runtime(profile)
    item.chrome.close = AsyncMock(side_effect=RuntimeError("unconfirmed"))
    parent = owner(item)
    parent._close_one = AsyncMock(side_effect=RuntimeError("unconfirmed"))
    limits = []
    calls = []

    class OversizedCdp:
        def __init__(self, _endpoint, *, max_size):
            limits.append(max_size)

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            pass

        async def call_in(self, _session, method, **_params):
            calls.append(method)
            raise ConnectionClosedError(Close(1009, "message too big"), None)

    monkeypatch.setattr(cleanup.browser_site_clear.browser_cdp, "CdpClient", OversizedCdp)
    await cleanup.clear_running(parent, profile, "example.com", "revoked")
    assert limits == [32 * 1024 * 1024]
    assert calls == ["Storage.getCookies"]
    parent._close_one.assert_awaited_once()
    item.chrome.close.assert_awaited_once()
    assert "example.com" in records.pending(profile)
    assert records.fenced(profile)
    assert outcomes(reset_records) == ["clear_failed"]


@pytest.mark.asyncio
async def test_close_that_leaves_a_leftover_keeps_the_fence(tmp_path, monkeypatch, reset_records):
    profile = str(tmp_path / "profile")
    records.end(profile, "https://example.com")
    item = runtime(profile)
    parent = owner(item)

    async def reaped_with_leftover(_runtime):
        item.leftover = True  # A part of the browser was not confirmed gone after the stop.
    parent._close_one = AsyncMock(side_effect=reaped_with_leftover)
    monkeypatch.setattr(cleanup.browser_site_clear, "clear", AsyncMock(side_effect=ConnectionError()))
    await cleanup.clear_running(parent, profile, "example.com", "revoked")
    parent._close_one.assert_awaited_once()
    assert "example.com" in records.pending(profile)
    assert records.fenced(profile)
    assert outcomes(reset_records) == ["clear_failed"]


@pytest.mark.asyncio
async def test_busy_action_times_out_closes_and_keeps_record(tmp_path, monkeypatch):
    profile = str(tmp_path / "profile")
    records.end(profile, "https://example.com")
    item = runtime(profile)
    parent = owner(item)
    monkeypatch.setattr(cleanup, "COMMAND_TIMEOUT", 0.01)
    await item.action_lock.acquire()
    try:
        await cleanup.clear_running(parent, profile, "example.com", "revoked")
    finally:
        item.action_lock.release()
    parent._close_one.assert_awaited_once()
    assert "example.com" in records.pending(profile)


@pytest.mark.asyncio
async def test_failed_close_terminates_chrome_and_keeps_record(tmp_path, monkeypatch):
    profile = str(tmp_path / "profile")
    records.end(profile, "https://example.com")
    item = runtime(profile)
    item.chrome.close = AsyncMock()
    parent = owner(item)
    parent._close_one = AsyncMock(side_effect=[RuntimeError("unverified"), None])
    monkeypatch.setattr(cleanup.browser_site_clear, "clear", AsyncMock(side_effect=ConnectionError()))
    await cleanup.clear_running(parent, profile, "example.com", "revoked")
    item.chrome.close.assert_awaited_once()
    assert parent._close_one.await_count == 2
    assert "example.com" in records.pending(profile)
    assert not records.fenced(profile)


@pytest.mark.parametrize("terminated", [True, False])
@pytest.mark.asyncio
async def test_unexpected_error_takes_the_failure_path(tmp_path, monkeypatch, caplog, reset_records, terminated):
    profile = str(tmp_path / "profile")
    records.end(profile, "https://example.com")
    item = runtime(profile)
    item.chrome.close = AsyncMock(side_effect=None if terminated else RuntimeError("stuck"))
    parent = owner(item)
    monkeypatch.setattr(records, "origins", lambda *_args: (_ for _ in ()).throw(ValueError("invalid journal")))
    parent._close_one = AsyncMock(side_effect=[RuntimeError("unverified"), None])
    await cleanup.clear_running(parent, profile, "example.com", "revoked")
    item.chrome.close.assert_awaited_once()
    assert "example.com" in records.pending(profile)
    assert records.fenced(profile) is not terminated
    assert "site clear failed for example.com (ValueError)" in caplog.text
    assert outcomes(reset_records) == ["clear_failed", "browser_closed"] if terminated else ["clear_failed"]


@pytest.mark.asyncio
async def test_cancel_inside_close_keeps_fence_and_pending_record(tmp_path, monkeypatch):
    profile = str(tmp_path / "profile")
    records.end(profile, "https://example.com")
    item = runtime(profile)
    parent = owner(item)
    closing = asyncio.Event()

    async def close_one(_runtime):
        closing.set()
        await asyncio.Event().wait()

    parent._close_one = close_one
    monkeypatch.setattr(cleanup.browser_site_clear, "clear", AsyncMock(side_effect=ConnectionError()))
    task = asyncio.create_task(cleanup.clear_running(parent, profile, "example.com", "revoked"))
    await closing.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert records.fenced(profile)
    assert records._states[(profile, "example.com")] is records.SiteState.PENDING
    assert "example.com" in records.pending(profile)


@pytest.mark.asyncio
async def test_no_running_holder_defers_and_a_newer_end_supersedes(tmp_path, monkeypatch, reset_records):
    monkeypatch.setattr(sys, "platform", "darwin")
    profile = str(tmp_path / "profile")
    records.end(profile, "https://example.com")
    copy = runtime(profile)
    copy.record.profile, copy.chrome = None, None
    parent = owner(copy)
    monkeypatch.setattr(launch, "drop_copy", lambda _record: None)
    await cleanup.clear_running(parent, profile, "example.com", "expired")
    assert "example.com" in records.pending(profile) and not records.fenced(profile)
    item = runtime(profile)
    parent = owner(item)

    async def clear(_endpoint, _site):
        records.end(profile, "https://example.com")
    monkeypatch.setattr(cleanup.browser_site_clear, "clear", clear)
    await cleanup.clear_running(parent, profile, "example.com", "revoked")
    assert "example.com" in records.pending(profile)
    assert outcomes(reset_records) == ["deferred", "superseded"]


def _throwaway(profile, session="first", started=True):
    """A browser on a throwaway profile whose owner's grants are recorded under ``profile`` (Linux): agent-browser's
    daemon launched its Chrome, so CORSIA holds no Chrome handle, only the daemon's binding once it started."""
    item = runtime(profile)
    item.record.profile, item.record.session, item.chrome = None, session, None
    item.record.binding = SimpleNamespace(pid=1) if started else None
    return item


def _linux_owner(*items, endpoints=None, dead=()):
    """An owner whose daemon answers `get cdp-url` per session from ``endpoints`` (a missing one fails); the
    sessions in ``dead`` have a daemon that is no longer alive."""
    from host_access.browser_cli import CommandResult
    parent = owner(items[0])
    parent._sessions = {item.record.session: item for item in items}
    calls = []
    parent._session_argv = lambda item, args: ("agent-browser", "--session", item.record.session, *args)

    async def observe(item):
        calls.append((item.record.session, ("observe",)))
        return SimpleNamespace(alive=item.record.session not in dead, binding=item.record.binding)
    parent._observe = observe

    async def invoke(argv, *, timeout):
        calls.append((argv[2], tuple(argv[3:])))
        assert parent._sessions[argv[2]].command_lock.locked()  # Read under the clear's own lock.
        url = (endpoints or {}).get(argv[2])
        stdout = '{"success":true,"data":{"cdpUrl":"%s"}}' % url if url else '{"success":false}'
        return CommandResult(0 if url else 1, stdout, "", completion="exited")
    parent._invoke = invoke
    return parent, calls


@pytest.mark.asyncio
async def test_where_no_browser_uses_the_saved_profile_a_grant_end_fences_and_clears_each_throwaway(
        tmp_path, monkeypatch, reset_records):
    """#4087: on Linux every agent browser is a throwaway whose Chrome agent-browser launched; the clear reaches
    each through its daemon's endpoint, and nothing is left owed."""
    monkeypatch.setattr(sys, "platform", "linux")
    profile = str(tmp_path / "profile")
    records.end(profile, "https://example.com")
    first, second = _throwaway(profile, "first"), _throwaway(profile, "second")
    parent, calls = _linux_owner(first, second, endpoints={"first": "ws://first", "second": "ws://second"})
    cleared = []

    async def clear(endpoint, site):
        for item in (first, second):  # Agent commands on every holder are refused while the site is cleared.
            with pytest.raises(cleanup.BrowserSessionError):
                cleanup.require_unfenced(item)
        cleared.append((endpoint, site))
    monkeypatch.setattr(cleanup.browser_site_clear, "clear", clear)
    await cleanup.clear_running(parent, profile, "example.com", "revoked")
    assert calls == [("first", ("observe",)), ("first", ("get", "cdp-url")),
                     ("second", ("observe",)), ("second", ("get", "cdp-url"))]  # Read only from a daemon seen alive.
    assert sorted(cleared) == [("ws://first", "https://example.com"), ("ws://second", "https://example.com")]
    assert not records.pending(profile) and not records.fenced(profile)
    assert outcomes(reset_records) == ["cleared"]


@pytest.mark.asyncio
async def test_where_no_browser_uses_the_saved_profile_an_unreadable_endpoint_closes_the_browser_and_keeps_the_record(
        tmp_path, monkeypatch, reset_records):
    """A throwaway whose endpoint can't be read is never reported cleared: it is closed, and the record stays."""
    monkeypatch.setattr(sys, "platform", "linux")
    profile = str(tmp_path / "profile")
    records.end(profile, "https://example.com")
    first, second = _throwaway(profile, "first"), _throwaway(profile, "second")
    parent, _calls = _linux_owner(first, second, endpoints={"first": "ws://first"})
    clear = AsyncMock()
    monkeypatch.setattr(cleanup.browser_site_clear, "clear", clear)
    await cleanup.clear_running(parent, profile, "example.com", "revoked")
    clear.assert_awaited_once_with("ws://first", "https://example.com")
    parent._close_one.assert_awaited_once_with(second)
    assert "example.com" in records.pending(profile)
    assert outcomes(reset_records) == ["clear_failed", "browser_closed"]


@pytest.mark.asyncio
@pytest.mark.parametrize("shape", ["launched_unobserved", "dead_daemon"])
async def test_where_no_browser_uses_the_saved_profile_a_browser_that_may_hold_the_site_unreached_is_closed(
        tmp_path, monkeypatch, reset_records, shape):
    """Never skipped as holding nothing, and never asked a command that could start a new browser on the session:
    a launch whose daemon was never observed may have loaded the site, and a dead daemon's command may start a
    new one. Either is closed, and the record stays."""
    monkeypatch.setattr(sys, "platform", "linux")
    profile = str(tmp_path / "profile")
    records.end(profile, "https://example.com")
    item = _throwaway(profile, started=shape == "dead_daemon")
    if shape == "launched_unobserved":
        from host_access.browser_cli import CommandResult
        item.attempt = CommandResult(0, "", "", completion="exited")  # Settled; its observation failed before a binding.
    parent, calls = _linux_owner(item, endpoints={"first": "ws://first"}, dead=("first",))
    clear = AsyncMock()
    monkeypatch.setattr(cleanup.browser_site_clear, "clear", clear)
    await cleanup.clear_running(parent, profile, "example.com", "revoked")
    assert ("first", ("get", "cdp-url")) not in calls and clear.await_count == 0
    parent._close_one.assert_awaited_once_with(item)
    assert "example.com" in records.pending(profile)
    assert outcomes(reset_records) == ["clear_failed", "browser_closed"]


@pytest.mark.asyncio
async def test_where_no_browser_uses_the_saved_profile_a_session_not_yet_started_holds_nothing(
        tmp_path, monkeypatch, reset_records):
    monkeypatch.setattr(sys, "platform", "linux")
    profile = str(tmp_path / "profile")
    records.end(profile, "https://example.com")
    parent, calls = _linux_owner(_throwaway(profile, started=False))
    clear = AsyncMock()
    monkeypatch.setattr(cleanup.browser_site_clear, "clear", clear)
    await cleanup.clear_running(parent, profile, "example.com", "revoked")
    assert calls == [] and clear.await_count == 0
    assert not records.pending(profile) and not records.fenced(profile)
    assert outcomes(reset_records) == ["cleared"]


@pytest.mark.asyncio
async def test_where_no_browser_uses_the_saved_profile_an_end_with_no_browser_open_is_cleared(
        tmp_path, monkeypatch, reset_records):
    monkeypatch.setattr(sys, "platform", "linux")
    profile = str(tmp_path / "profile")
    records.end(profile, "https://example.com")
    parent = owner(_throwaway(profile))
    parent._sessions.clear()
    await cleanup.clear_running(parent, profile, "example.com", "expired")
    assert not records.pending(profile) and not records.fenced(profile)
    assert outcomes(reset_records) == ["cleared"]


@pytest.mark.asyncio
@pytest.mark.parametrize("copy_of,started", [(None, False), ("other", False), (None, True)])
async def test_where_no_browser_uses_the_saved_profile_a_fresh_throwaway_lowers_a_stranded_fence(
        tmp_path, monkeypatch, reset_records, copy_of, started):
    """A fence a failed clear left with no other browser holding the site: the next fresh throwaway lowers it, as a
    saved-profile launch does; a copy, which only starts from a running holder, never does, nor does a throwaway
    whose daemon already started (it may still hold the site; it has no CORSIA Chrome handle to show that)."""
    monkeypatch.setattr(sys, "platform", "linux")
    profile = str(tmp_path / "profile")
    records.end(profile, "https://example.com")
    item = _throwaway(profile, started=started)
    item.record.copy_of = copy_of
    await cleanup.lift_stranded_fence(owner(item), item)
    assert records.fenced(profile) is (copy_of is not None or started)


@pytest.mark.asyncio
@pytest.mark.parametrize("saved", [True, False])
async def test_a_session_records_grants_under_its_owners_profile_on_every_platform(tmp_path, monkeypatch, saved):
    monkeypatch.setattr(sys, "platform", "darwin" if saved else "linux")
    monkeypatch.setattr(launch.browser_launch, "profile_dir", lambda _thread: tmp_path / "owner")
    from host_access import browser_grant_effects
    profile, _notice = await launch.resolve_profile("thread")
    assert profile == (str(tmp_path / "owner") if saved else None)
    assert await browser_grant_effects.session_profile("thread", profile) == str(tmp_path / "owner")
    monkeypatch.setattr(launch.browser_launch, "profile_dir", lambda _thread: None)  # An owner that can't be resolved.
    assert await browser_grant_effects.session_profile("thread", None) is None


@pytest.mark.asyncio
async def test_launch_clears_before_return_and_failure_keeps_record(tmp_path, monkeypatch, reset_records):
    profile = str(tmp_path / "profile")
    records.end(profile, "https://example.com")
    item = runtime(profile)
    call = AsyncMock(side_effect=ConnectionError())
    monkeypatch.setattr(cleanup.browser_site_clear, "clear", call)
    with pytest.raises(cleanup.PendingClearError):
        await cleanup.recover_launch(item)
    assert "example.com" in records.pending(profile)
    call.side_effect = None
    await cleanup.recover_launch(item)
    assert not records.pending(profile)
    assert outcomes(reset_records) == ["clear_failed", "cleared"]
    assert {kwargs["properties"]["cause"] for _args, kwargs in reset_records} == {cleanup.LAUNCH}


def test_corrupt_kept_file_is_preserved(tmp_path, caplog):
    profile = str(tmp_path / "profile")
    path = launch.kept_signins_path(profile)
    path.write_text("invalid")
    records.end(profile, "https://example.com")
    with pytest.raises(ValueError):
        browser_grant_copy.merge(profile, [])
    assert browser_grant_copy.kept(profile) == []
    browser_grant_copy.drop(profile, "example.com")
    assert path.read_text() == "invalid"
    assert "kept browser sign-ins unreadable" in caplog.text


@pytest.mark.asyncio
async def test_corrupt_kept_file_does_not_fail_launch_and_the_clear_still_runs(tmp_path, monkeypatch):
    profile = str(tmp_path / "profile")
    path = launch.kept_signins_path(profile)
    path.write_text("invalid")
    records.end(profile, "https://example.com")
    item = runtime(profile)
    clear = AsyncMock()
    monkeypatch.setattr(cleanup.browser_site_clear, "clear", clear)
    await cleanup.recover_launch(item)
    await launch.apply_kept_signins(item)
    clear.assert_awaited_once_with("ws://test", "https://example.com")
    assert not records.pending(profile)
    assert path.read_text() == "invalid"


def test_copy_writeback_filters_pending_site(tmp_path):
    profile = str(tmp_path / "profile")
    first = {"name": "a", "value": "one", "domain": ".example.com", "path": "/"}
    second = {"name": "b", "value": "two", "domain": ".other.org", "path": "/"}
    records.end(profile, "https://example.com")
    browser_grant_copy.merge(profile, [first, second])
    assert launch._read_cookies(launch.kept_signins_path(profile)) == [second]


SID = {"name": "sid", "value": "one", "domain": ".example.com", "path": "/"}


def _copy_and_holder(tmp_path, monkeypatch, calls, cleared=None):
    profile = str(tmp_path / "profile")
    holder = runtime(profile)
    holder.record.terminal_state = "running"
    copy = runtime(profile)
    copy.record = SimpleNamespace(profile=None, site_profile=profile, copy_of="thread", thread_id="copy", show_window=True,
                                  session="s-copy", terminal_state="resetting")
    copy.chrome = SimpleNamespace(endpoint="ws://copy", closed=False, frames=None, temporary_profile=tmp_path / "copy")
    parent = owner(holder)
    parent._sessions["copy"] = copy

    class Cdp:
        def __init__(self, endpoint, **_kwargs):
            self.endpoint = endpoint

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_exc):
            return False

        async def call(self, method, **params):
            if method == "Storage.getCookies":
                return {"cookies": [SID]}
            if cleared is not None:  # A clear not held off by the holder's lock runs to its end here.
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(cleared.wait(), 1)
            calls.append(("set", self.endpoint, [cookie["domain"] for cookie in params["cookies"]]))
            return {}
    monkeypatch.setattr(launch.browser_cdp, "CdpClient", Cdp)
    monkeypatch.setattr(launch, "resolve_profile", AsyncMock(return_value=(profile, None)))
    return profile, holder, copy, parent


@pytest.mark.asyncio
async def test_a_clear_started_after_kept_is_read_waits_until_set_cookies_ran(tmp_path, monkeypatch, reset_records):
    calls, cleared = [], asyncio.Event()
    profile, _holder, copy, parent = _copy_and_holder(tmp_path, monkeypatch, calls, cleared)
    loop = asyncio.get_running_loop()
    clears = []
    original = browser_grant_copy.kept

    def kept_then_end(path):
        rows = original(path)  # Read before the end: the site is still in it.
        records.end(profile, "https://example.com")
        loop.call_soon_threadsafe(lambda: clears.append(
            asyncio.ensure_future(cleanup.clear_running(parent, profile, "example.com", "revoked"))))
        return rows

    async def clear(endpoint, _site):
        calls.append(("clear", endpoint))
        cleared.set()
    monkeypatch.setattr(browser_grant_copy, "kept", kept_then_end)
    monkeypatch.setattr(cleanup.browser_site_clear, "clear", clear)
    async with copy.command_lock:  # As _close_runtime holds it.
        await launch.keep_copy_signins(parent, copy)
    await asyncio.gather(*clears)
    assert calls == [("set", "ws://test", [".example.com"]), ("clear", "ws://test"), ("clear", "ws://copy")]
    assert launch._read_cookies(launch.kept_signins_path(profile)) == []
    assert not records.pending(profile) and not records.fenced(profile)


@pytest.mark.asyncio
@pytest.mark.parametrize("busy", ["timeout", "closed_while_waiting"])
async def test_a_busy_or_closing_holder_leaves_kept_sign_ins_for_the_next_launch(tmp_path, monkeypatch, caplog, busy):
    calls = []
    profile, holder, copy, parent = _copy_and_holder(tmp_path, monkeypatch, calls)
    monkeypatch.setattr(cleanup, "COMMAND_TIMEOUT", 0.05 if busy == "timeout" else 5)
    await holder.command_lock.acquire()
    closing = None
    if busy == "closed_while_waiting":
        async def close_holder():
            await asyncio.sleep(0.05)
            holder.record.terminal_state = "resetting"
            holder.command_lock.release()
        closing = asyncio.ensure_future(close_holder())
    await launch.keep_copy_signins(parent, copy)
    if closing is not None:
        await closing
    else:
        holder.command_lock.release()
        assert "kept browser sign-ins wait for the next launch (TimeoutError)" in caplog.text
    assert calls == []
    assert launch._read_cookies(launch.kept_signins_path(profile)) == [{**SID, browser_copy_state.SEEDED: None}]


@pytest.mark.asyncio
@pytest.mark.parametrize("holder_now", ["one", "newer", None])
async def test_a_copy_sign_in_never_replaces_one_the_holder_made_after_the_copy_started(tmp_path, monkeypatch, holder_now):
    """#2860: the copy started from sid=one and signed in again (two). Had the holder signed in again as well
    (newer), that sign-in is the later one and stays; otherwise the copy's is kept for the holder, as before."""
    profile = str(tmp_path / "profile")
    holder = runtime(profile)
    holder.record.terminal_state = "running"
    copy = runtime(profile)
    copy.record = SimpleNamespace(profile=None, site_profile=profile, copy_of="thread", thread_id="copy", show_window=True,
                                  session="s-copy", terminal_state="resetting")
    copy.chrome = SimpleNamespace(endpoint="ws://copy", closed=False, frames=None, temporary_profile=tmp_path / "copy")
    parent = owner(holder)
    parent._sessions["copy"] = copy
    started = tmp_path / "copy.json"
    launch._write_cookies(started, [SID])  # What the copy started from.
    monkeypatch.setattr(launch.browser_launch, "copy_path", lambda _session: started)
    jar = {"ws://copy": [{**SID, "value": "two"}], "ws://test": [] if holder_now is None else [{**SID, "value": holder_now}]}

    class Cdp:
        def __init__(self, endpoint, **_kwargs):
            self.endpoint = endpoint

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_exc):
            return False

        async def call(self, method, **params):
            if method == "Storage.getCookies":
                return {"cookies": list(jar[self.endpoint])}
            sent = {launch._cookie_key(cookie): cookie for cookie in params["cookies"]}
            jar[self.endpoint] = [*(c for c in jar[self.endpoint] if launch._cookie_key(c) not in sent), *sent.values()]
            return {}
    monkeypatch.setattr(launch.browser_cdp, "CdpClient", Cdp)
    monkeypatch.setattr(launch, "resolve_profile", AsyncMock(return_value=(profile, None)))
    await launch.keep_copy_signins(parent, copy)
    assert [cookie["value"] for cookie in jar["ws://test"]] == ["newer" if holder_now == "newer" else "two"]
    assert all(browser_copy_state.SEEDED not in cookie for cookie in jar["ws://test"])
    assert launch._read_cookies(launch.kept_signins_path(profile)) == []


def _fresh(profile):
    item = runtime(profile)
    item.chrome = None  # Admitted, not launched yet.
    return item


@pytest.mark.asyncio
async def test_a_fence_no_browser_holds_is_lowered_before_the_launch_that_clears(tmp_path, reset_records):
    profile = str(tmp_path / "profile")
    records.end(profile, "https://example.com")
    item = _fresh(profile)
    await cleanup.lift_stranded_fence(owner(item), item)
    # The launch's recover_launch still owes the clear: the record stays PENDING.
    assert not records.fenced(profile) and "example.com" in records.pending(profile)


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["holder_running", "launched", "pane", "copy", "not_pending"])
async def test_the_fence_stays_while_anything_still_needs_it(tmp_path, monkeypatch, reset_records, case):
    profile = str(tmp_path / "profile")
    records.end(profile, "https://example.com")
    item = _fresh(profile)
    parent = owner(item)
    if case == "holder_running":
        other = runtime(profile)
        other.record = SimpleNamespace(profile=profile, site_profile=profile, copy_of=None, thread_id="other", show_window=True,
                                       terminal_state="running")
        parent._sessions["other"] = other
    elif case == "launched":
        item.chrome = SimpleNamespace(endpoint="ws://test", closed=False, frames=None)
    elif case == "copy":
        item.record = SimpleNamespace(profile=None, site_profile=profile, copy_of="other", thread_id="thread", show_window=True)
    elif case == "not_pending":
        monkeypatch.setattr(records, "pending", lambda _profile: {})
    await cleanup.lift_stranded_fence(parent, item, pane=case == "pane")
    assert records.fenced(profile)


@pytest.mark.asyncio
@pytest.mark.parametrize("other_is", ["never_started", "starting", "client_ran", "started", "chrome_open"])
async def test_only_a_session_that_never_started_lets_the_fence_be_lowered(tmp_path, reset_records, other_is):
    profile = str(tmp_path / "profile")
    records.end(profile, "https://example.com")
    item = _fresh(profile)
    parent = owner(item)
    other = _fresh(profile)
    other.record = SimpleNamespace(profile=None, site_profile=profile, copy_of="thread", thread_id="other", show_window=True,
                                   terminal_state="running", binding=object() if other_is == "started" else None)
    if other_is == "starting":
        await other.command_lock.acquire()
    elif other_is == "client_ran":
        other.attempt = object()
    elif other_is == "chrome_open":
        other.chrome = SimpleNamespace(endpoint="ws://other", closed=False, frames=None)
    parent._sessions["other"] = other
    await cleanup.lift_stranded_fence(parent, item)
    assert bool(records.fenced(profile)) is (other_is != "never_started")
    assert "example.com" in records.pending(profile)  # Either way the clear is still owed.


@pytest.mark.asyncio
@pytest.mark.parametrize("state,exited,lowered", [
    ("death_unverified", False, True), ("resetting", True, True), ("resetting", False, False)])
async def test_a_holder_whose_close_failed_or_finished_late_is_reaped_before_the_fence_is_lowered(
        tmp_path, monkeypatch, reset_records, state, exited, lowered):
    from host_access import browser_session_reap
    profile = str(tmp_path / "profile")
    records.end(profile, "https://example.com")
    item = _fresh(profile)
    parent = owner(item)
    stale = runtime(profile)
    stale.record = SimpleNamespace(profile=profile, site_profile=profile, copy_of=None, thread_id="stale", show_window=True,
                                   terminal_state=state, binding=None)
    stale.close_acknowledged = True
    parent._sessions["stale"] = stale
    parent._restart_notices = {}
    monkeypatch.setattr(browser_session_reap, "_exited", lambda _binding: exited)
    reaped = []

    async def reap(owner_arg, target):
        reaped.append(target)
        owner_arg._sessions.pop(target.record.thread_id)
        return True
    monkeypatch.setattr(browser_session_reap, "reap", reap)
    await cleanup.lift_stranded_fence(parent, item)
    # One still exiting may still hold the site, so the fence stays.
    assert reaped == ([stale] if lowered else []) and bool(records.fenced(profile)) is not lowered
