"""Every grant-end cause journals the site, including an unattended deadline."""
import threading
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

import infra.saved_login_fills as fills
import infra.saved_logins as saved_logins
from infra import credential_scope, key_store, saved_login_scope
from infra.database import get_db
from host_access import browser_grant_cleanup as cleanup, browser_grant_effects as effects, browser_grant_records as records
from tests.test_saved_login_fills import AGENT_THREAD, PERSON, world  # noqa: F401


@pytest.fixture(autouse=True)
def clear_memory():
    for state in (records._states, records._grants, records._generation, records._fences):
        state.clear()
    yield
    for state in (records._states, records._grants, records._generation, records._fences):
        state.clear()


def restart(monkeypatch):
    monkeypatch.setattr(records, "_states", {})
    monkeypatch.setattr(records, "_grants", {})


def approve(login, *, standing=False, seconds=60):
    request = fills.request_fill(AGENT_THREAD, login)
    return fills.approve_fill(request["id"], user_id=PERSON, revision=request["revision"],
                              application_hash=request["application_hash"],
                              until_revoked=standing, duration_seconds=None if standing else seconds)


def revoke(grant):
    fills.revoke_fill(grant["id"], user_id=PERSON, revision=grant["revision"],
                      application_hash=grant["application_hash"])


def remove_standing(login):
    revision = credential_scope.get(get_db(), 'login', login)['revision']
    saved_login_scope.change_scope('login', login,
                                   {'everyone': False, 'projects': [], 'outside': False, 'agents': []},
                                   expected_revision=revision)


def pending_site():
    item = type("Owner", (), {"user_id": PERSON})()
    return records.pending(effects.profile(item))


@pytest.mark.parametrize("cause", ["revoke", "delete", "out_of_date", "standing"])
def test_end_causes_leave_pending_site(world, cause):
    grant = approve(world["login"], standing=cause == "standing")
    if cause == "standing":
        remove_standing(world['login'])
    elif cause == "revoke":
        revoke(grant)
    elif cause == "delete":
        saved_logins.delete_login(world["login"])
        fills.end_for_login(world["login"], deleted=True)
    else:
        saved_logins.mark_out_of_date(world["login"])
        fills.end_for_login(world["login"], deleted=False)
    assert "example.com" in pending_site()


@pytest.mark.asyncio
async def test_standing_approval_writes_no_record_and_restart_clears_nothing(world, monkeypatch):
    approve(world["login"], standing=True)
    profile = effects.profile(SimpleNamespace(user_id=PERSON))
    assert records._read(profile) == []
    assert records._grants == {}
    restart(monkeypatch)
    clear = AsyncMock()
    monkeypatch.setattr(cleanup.browser_site_clear, "clear", clear)
    runtime = SimpleNamespace(record=SimpleNamespace(profile=profile, show_window=True), chrome=SimpleNamespace(endpoint="ws://test", frames=None))
    await cleanup.recover_launch(runtime)
    clear.assert_not_awaited()
    assert not records.pending(profile)


@pytest.mark.asyncio
@pytest.mark.parametrize("cause", ["revoke", "delete"])
async def test_standing_end_journals_then_clears(world, monkeypatch, cause):
    grant = approve(world["login"], standing=True)
    profile = effects.profile(SimpleNamespace(user_id=PERSON))
    assert records._read(profile) == []
    assert records._grants == {}
    assert records.SiteState.ARMED not in records._states.values()
    if cause == "revoke":
        remove_standing(world['login'])
    else:
        saved_logins.delete_login(world["login"])
        fills.end_for_login(world["login"], deleted=True)
    assert "example.com" in records.pending(profile)
    assert records._grants == {}
    clear = AsyncMock()
    monkeypatch.setattr(cleanup.browser_site_clear, "clear", clear)
    runtime = SimpleNamespace(record=SimpleNamespace(profile=profile, show_window=True), chrome=SimpleNamespace(endpoint="ws://test", frames=None))
    await cleanup.recover_launch(runtime)
    clear.assert_awaited_once_with("ws://test", "https://example.com")
    assert records._read(profile) == []


def test_standing_end_does_not_decrement_timed_grant(tmp_path):
    profile = str(tmp_path / "profile")
    site = "https://example.com"
    records.arm(profile, site)
    generation = records.end(profile, site, counted=False)
    assert records._grants[(profile, "example.com")] == 1
    assert records.complete(profile, "example.com", generation)
    assert records._states[(profile, "example.com")] is records.SiteState.ARMED
    assert records._read(profile) == [site]


@pytest.mark.asyncio
async def test_failed_journal_write_leaves_standing_grant_active(world, monkeypatch):
    grant = approve(world["login"], standing=True)
    profile = effects.profile(SimpleNamespace(user_id=PERSON))
    def fail_write(*_args):
        raise OSError("write failed")
    with monkeypatch.context() as failure:
        failure.setattr(records, "_write", fail_write)
        with pytest.raises(OSError, match="write failed"):
            remove_standing(world['login'])
        assert saved_login_scope.may_fill(AGENT_THREAD, world['login'])
        assert records.fenced(profile)
        assert pending_site() == {}
    restart(monkeypatch)
    clear = AsyncMock()
    monkeypatch.setattr(cleanup.browser_site_clear, "clear", clear)
    runtime = SimpleNamespace(record=SimpleNamespace(profile=profile, show_window=True), chrome=SimpleNamespace(endpoint="ws://test", frames=None))
    await cleanup.recover_launch(runtime)
    clear.assert_not_awaited()
    assert not records.pending(profile)


@pytest.mark.asyncio
async def test_failed_revocation_commit_leaves_journal_for_restart(world, monkeypatch):
    grant = approve(world["login"], standing=True)
    real_transaction = saved_login_scope.write_transaction
    @contextmanager
    def failing_transaction(*args, **kwargs):
        with real_transaction(*args, **kwargs) as db:
            yield db
            raise RuntimeError("commit failed")
    monkeypatch.setattr(saved_login_scope, "write_transaction", failing_transaction)
    submitted = []
    def hold_clear(coro):
        submitted.append(True)
        coro.close()
    monkeypatch.setattr(effects.app_loop, "submit", hold_clear)
    with pytest.raises(RuntimeError, match="commit failed"):
        remove_standing(world['login'])
    assert saved_login_scope.may_fill(AGENT_THREAD, world['login'])
    assert submitted == [True]
    assert "example.com" in pending_site()
    profile = effects.profile(SimpleNamespace(user_id=PERSON))
    clear = AsyncMock()
    monkeypatch.setattr(cleanup.browser_site_clear, "clear", clear)
    runtime = SimpleNamespace(record=SimpleNamespace(profile=profile, show_window=True), chrome=SimpleNamespace(endpoint="ws://test", frames=None))
    await cleanup.recover_launch(runtime)
    clear.assert_awaited_once_with("ws://test", "https://example.com")
    assert not records.pending(profile)


def request_item(seconds):
    """A saved-item request on the login's site, opened as ``infra.saved_item_fills`` opens one."""
    return fills.open_request(
        AGENT_THREAD, fills.thread_record(AGENT_THREAD), seconds,
        lambda approval: approval.kind == fills.ITEM and approval.item == "member-number",
        kind=fills.ITEM, login_id=None, item="member-number", item_label="Member number",
        site="https://example.com", username="",
    )


@pytest.mark.parametrize("standing", [False, True])
def test_item_grant_writes_no_record_and_its_revoke_leaves_a_login_grant_armed(world, monkeypatch, standing):
    submitted = []
    def hold_clear(coro):
        submitted.append(True)
        coro.close()
    monkeypatch.setattr(effects.app_loop, "submit", hold_clear)
    profile = effects.profile(SimpleNamespace(user_id=PERSON))
    key = (profile, "example.com")
    timers = set(effects._timers)
    key_store.add_entry('member-number', 'Member number', '', added_by_thread_id=None, added_by_name=None)
    key_store.set_value('member-number', 'test-item-value')
    request = request_item(None if standing else 60)
    item_grant = fills.approve_fill(request["id"], user_id=PERSON, revision=request["revision"],
                                    application_hash=request["application_hash"],
                                    until_revoked=standing, duration_seconds=None if standing else 60)
    assert records._read(profile) == []
    assert records._grants == {} and records._states == {}
    assert set(effects._timers) == timers
    login_grant = approve(world["login"])
    assert records._states[key] is records.SiteState.ARMED
    count = records._grants[key]
    if standing:
        revision = credential_scope.get(get_db(), 'item', 'member-number')['revision']
        saved_login_scope.change_scope('item', 'member-number',
                                      {'everyone': False, 'projects': [], 'outside': False, 'agents': []},
                                      expected_revision=revision)
    else:
        revoke(item_grant)
    assert item_grant["id"] not in fills._approvals
    assert not records.pending(profile)
    assert not submitted
    assert records._states[key] is records.SiteState.ARMED
    assert records._grants[key] == count
    assert records._read(profile) == ["https://example.com"]
    assert login_grant["id"] in fills._approvals


def test_deadline_ends_grant_without_read(world, monkeypatch):
    ended = threading.Event()
    original = effects.end
    def capture(item, commit, cause):
        original(item, commit, cause)
        ended.set()
    monkeypatch.setattr(effects, "end", capture)
    grant = approve(world["login"], seconds=1)
    assert ended.wait(4)
    assert grant["id"] not in fills._approvals
    assert "example.com" in pending_site()


def test_an_end_with_no_app_loop_defers_the_clear_to_the_next_launch(tmp_path, monkeypatch):
    target = str(tmp_path / "profile")
    monkeypatch.setattr(effects, "profile", lambda _item: target)
    monkeypatch.setattr(effects.app_loop, "_LOOP", None)
    released, events = [], []
    release = records.release
    monkeypatch.setattr(records, "release", lambda *args: (released.append(args), release(*args)))
    monkeypatch.setattr(effects, "emit_product_event", lambda *args, **kwargs: events.append((args, kwargs)))
    effects.end(SimpleNamespace(id="grant", kind="login", site="https://login.example.com"), lambda: None, "expired")
    assert released == [(target, "example.com")]
    assert not records.fenced(target)
    assert records.pending(target) == {"example.com": (["https://login.example.com"], 1)}
    assert events == [(("browser_signout", "site_clear"), {"properties": {"outcome": "deferred", "cause": "expired"}})]


def test_retry_after_failed_timed_end_does_not_decrement_another_grant(tmp_path, monkeypatch):
    target = str(tmp_path / 'profile')
    site = 'https://example.com'
    monkeypatch.setattr(effects, 'profile', lambda _item: target)
    monkeypatch.setattr(effects.app_loop, 'submit', lambda coro: coro.close())
    records.arm(target, site)
    records.arm(target, site)
    item = SimpleNamespace(id='one', kind='login', site=site, standing=False)
    def fail():
        raise RuntimeError('commit failed')
    with pytest.raises(RuntimeError, match='commit failed'):
        effects.end(item, fail, 'revoked')
    effects.end(item, lambda: None, 'revoked')
    assert records._grants[(target, 'example.com')] == 1


@pytest.mark.asyncio
async def test_failed_end_then_retry_releases_fence_and_keeps_other_grant(tmp_path, monkeypatch):
    from tests.test_browser_grant_cleanup import owner, runtime

    target = str(tmp_path / 'profile')
    site = 'https://example.com'
    monkeypatch.setattr(effects, 'profile', lambda _item: target)
    records.arm(target, site)
    records.arm(target, site)
    item = SimpleNamespace(id='one', kind='login', site=site)
    jobs = []
    monkeypatch.setattr(effects.app_loop, 'submit', jobs.append)
    parent = owner(runtime(target))
    clear = AsyncMock()
    monkeypatch.setattr(cleanup.browser_site_clear, 'clear', clear)
    async def run_clear(profile, domain, cause):
        await cleanup.clear_running(parent, profile, domain, cause)
    monkeypatch.setattr(effects, '_clear', run_clear)
    def fail():
        raise RuntimeError('commit failed')
    with pytest.raises(RuntimeError, match='commit failed'):
        effects.end(item, fail, 'revoked')
    assert not records.fenced(target)
    assert records._grants[(target, 'example.com')] == 2
    assert not jobs
    effects.end(item, lambda: None, 'revoked')
    assert records.fenced(target)
    assert len(jobs) == 1
    await jobs[0]
    assert not records.fenced(target)
    assert records._grants[(target, 'example.com')] == 1
    assert records._states[(target, 'example.com')] is records.SiteState.ARMED
    cleanup.require_unfenced(parent._sessions[next(iter(parent._sessions))])
    clear.assert_awaited_once_with('ws://test', site)


@pytest.mark.asyncio
async def test_two_grant_ends_in_one_pending_window_clear_once(tmp_path, monkeypatch):
    from tests.test_browser_grant_cleanup import owner, runtime

    target = str(tmp_path / 'profile')
    site = 'https://example.com'
    monkeypatch.setattr(effects, 'profile', lambda _item: target)
    records.arm(target, site)
    records.arm(target, site)
    jobs = []
    monkeypatch.setattr(effects.app_loop, 'submit', jobs.append)
    parent = owner(runtime(target))
    clear = AsyncMock()
    monkeypatch.setattr(cleanup.browser_site_clear, 'clear', clear)
    async def run_clear(profile, domain, cause):
        await cleanup.clear_running(parent, profile, domain, cause)
    monkeypatch.setattr(effects, '_clear', run_clear)
    for grant_id in ('one', 'two'):
        effects.end(SimpleNamespace(id=grant_id, kind='login', site=site), lambda: None, 'revoked')
    assert len(jobs) == 2 and records.fenced(target)
    for job in jobs:
        await job
    clear.assert_awaited_once_with('ws://test', site)
    assert not records.fenced(target)
    assert not records.pending(target)


def test_one_failed_grant_end_leaves_the_others_ending_and_reads_working(monkeypatch):
    expired = {key: SimpleNamespace(id=key, live=lambda _now: False) for key in ("bad", "good")}
    monkeypatch.setattr(fills, "_approvals", dict(expired))
    def end(item, commit, _cause):
        if item.id == "bad":
            raise OSError("record write failed")
        commit()
    monkeypatch.setattr(effects, "end", end)
    assert [item.id for item in fills._prune(0)] == ["good"]
    assert list(fills._approvals) == ["bad"]  # kept for the next prune, still not live
    monkeypatch.setattr(effects, "end", lambda item, commit, _cause: commit())
    assert [item.id for item in fills._prune(0)] == ["bad"]
    assert not fills._approvals
