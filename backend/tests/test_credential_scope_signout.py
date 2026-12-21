"""Scope changes journal sign-out without decrementing unrelated timed grants."""
from contextlib import contextmanager
from unittest.mock import AsyncMock

import pytest

from host_access import browser_grant_effects as effects, browser_grant_records as records
from infra import saved_login_fills as fills, saved_login_scope as scope, saved_logins, saved_login_results
from tests.test_credential_scope import world  # noqa: F401


@pytest.fixture
def signout(world, tmp_path, monkeypatch):
    monkeypatch.setattr('infra.config.STATE_ROOT', tmp_path / 'state')
    monkeypatch.setattr(fills, '_approvals', {})
    for name in ('_states', '_grants', '_generation', '_fences'):
        monkeypatch.setattr(records, name, {})
    scheduled = []
    def hold(coro):
        if coro.cr_code.co_name == '_clear':
            assert not fills._lock._is_owned()
            scheduled.append(dict(records._grants))
        coro.close()
    monkeypatch.setattr(effects.app_loop, 'submit', hold)
    login = saved_logins.save_login(site='https://example.com', username='name',
                                    password='[REDACTED]', saved_by='person')  # gitleaks:allow
    profile = effects.owner_profile('person')
    return login, profile, scheduled


def selection(*agents, everyone=False):
    return {'everyone': everyone, 'projects': [], 'outside': False, 'agents': list(agents)}


def choose(login, value, revision=0):
    return scope.change_scope('login', login, value, expected_revision=revision)['revision']


def test_scope_only_removal_signs_out_and_remaining_agent_can_fill(signout):
    login, profile, scheduled = signout
    revision = choose(login, selection('root', 'other'))
    assert scope.may_fill('root', login) and scope.may_fill('other', login)
    assert not fills._approvals and not records._read(profile)
    choose(login, selection('other'), revision)
    assert not scope.may_fill('root', login)
    assert scope.may_fill('other', login) and not fills._approvals
    assert 'example.com' in records.pending(profile)
    assert len(scheduled) == 1


def test_everyone_narrowing_and_add_only(signout):
    login, profile, scheduled = signout
    revision = choose(login, selection('root'))
    revision = choose(login, selection('root', 'other'), revision)
    assert not scheduled and not records.pending(profile)
    revision = choose(login, selection(everyone=True), revision)
    assert not scheduled
    choose(login, selection('other'), revision)
    assert len(scheduled) == 1 and 'example.com' in records.pending(profile)


def test_removed_timed_grant_decrements_once(signout):
    login, profile, scheduled = signout
    revision = choose(login, selection('root', 'other'))
    request = fills.request_fill('root', login)
    fills.approve_fill(request['id'], user_id='person', revision=request['revision'],
                       application_hash=request['application_hash'], duration_seconds=60)
    key = (profile, 'example.com')
    assert records._grants[key] == 1
    choose(login, selection('other'), revision)
    assert records._grants[key] == 0
    assert 'example.com' in records.pending(profile)
    assert len(scheduled) == 2
    assert all(snapshot[key] == 0 for snapshot in scheduled)
    assert scope.may_fill('other', login)


@pytest.mark.asyncio
async def test_save_with_timed_grant_runs_one_clear(signout, monkeypatch):
    from host_access import browser_grant_cleanup as cleanup
    from tests.test_browser_grant_cleanup import owner, runtime

    login, profile, _ = signout
    revision = choose(login, selection('root', 'other'))
    request = fills.request_fill('root', login)
    fills.approve_fill(request['id'], user_id='person', revision=request['revision'],
                       application_hash=request['application_hash'], duration_seconds=60)
    jobs = []
    monkeypatch.setattr(effects.app_loop, 'submit', jobs.append)
    parent = owner(runtime(profile))
    clear = AsyncMock()
    monkeypatch.setattr(cleanup.browser_site_clear, 'clear', clear)
    async def run_clear(target, domain, cause):
        await cleanup.clear_running(parent, target, domain, cause)
    monkeypatch.setattr(effects, '_clear', run_clear)
    choose(login, selection('other'), revision)
    assert len(jobs) == 2 and records._grants[(profile, 'example.com')] == 0
    for job in jobs:
        await job
    clear.assert_awaited_once_with('ws://test', 'https://example.com')
    assert not records.pending(profile)


@pytest.mark.asyncio
async def test_scope_removal_of_two_live_grants_clears_once(signout, monkeypatch):
    from host_access import browser_grant_cleanup as cleanup
    from tests.test_browser_grant_cleanup import owner, runtime

    login, profile, _ = signout
    revision = choose(login, selection('root', 'other'))
    for agent in ('root', 'other'):
        request = fills.request_fill(agent, login)
        fills.approve_fill(request['id'], user_id='person', revision=request['revision'],
                           application_hash=request['application_hash'], duration_seconds=60)
    jobs = []
    monkeypatch.setattr(effects.app_loop, 'submit', jobs.append)
    parent = owner(runtime(profile))
    clear = AsyncMock()
    monkeypatch.setattr(cleanup.browser_site_clear, 'clear', clear)
    async def run_clear(target, domain, cause):
        await cleanup.clear_running(parent, target, domain, cause)
    monkeypatch.setattr(effects, '_clear', run_clear)
    choose(login, selection(), revision)
    assert len(jobs) == 3
    for job in jobs:
        await job
    clear.assert_awaited_once_with('ws://test', 'https://example.com')
    assert not records.fenced(profile)
    assert not records.pending(profile)


def test_item_change_never_signs_out(signout, monkeypatch):
    login, profile, scheduled = signout
    calls = []
    original = effects.stage_site_end
    def stage(*args, **kwargs):
        calls.append((args, kwargs))
        return original(*args, **kwargs)
    monkeypatch.setattr(effects, 'stage_site_end', stage)
    first = scope.change_scope('item', 'item-key', selection('root'), expected_revision=0)
    scope.change_scope('item', 'item-key', selection(), expected_revision=first['revision'])
    assert not calls and not scheduled and not records.pending(profile)
    revision = choose(login, selection('root'))
    choose(login, selection(), revision)
    assert len(calls) == 1 and len(scheduled) == 1


@pytest.mark.parametrize('action', ['delete', 'rejected'])
def test_scope_only_login_end_signs_out(signout, action):
    login, profile, scheduled = signout
    choose(login, selection('root'))
    assert not fills._approvals
    if action == 'delete':
        saved_logins.delete_login(login)
    else:
        saved_login_results.fill_failed('root', login)
    assert 'example.com' in records.pending(profile)
    assert len(scheduled) == 1


@pytest.mark.parametrize(('chosen', 'should_clear'), [
    (selection('missing-root'), False),
    ({**selection(), 'projects': ['missing-project']}, False),
    (selection('root'), True),
    ({**selection(), 'projects': ['p']}, True),
])
def test_login_end_only_signs_out_matching_owner_roots(signout, chosen, should_clear):
    login, profile, scheduled = signout
    choose(login, chosen)
    saved_logins.delete_login(login)
    assert bool(scheduled) is should_clear
    assert bool(records.pending(profile)) is should_clear


@pytest.mark.asyncio
@pytest.mark.parametrize('action', ['delete', 'rejected'])
@pytest.mark.parametrize('rollback', [False, True])
async def test_login_end_releases_fence_after_transaction(signout, monkeypatch, action, rollback):
    from host_access import browser_grant_cleanup as cleanup
    from infra import credential_generations
    from tests.test_browser_grant_cleanup import owner, runtime

    login, profile, _ = signout
    choose(login, selection('root'))
    jobs = []
    monkeypatch.setattr(effects.app_loop, 'submit', jobs.append)
    parent = owner(runtime(profile))
    clear = AsyncMock()
    monkeypatch.setattr(cleanup.browser_site_clear, 'clear', clear)
    async def run_clear(target, domain, cause):
        await cleanup.clear_running(parent, target, domain, cause)
    monkeypatch.setattr(effects, '_clear', run_clear)
    if rollback:
        def fail(*args, **kwargs):
            raise RuntimeError('failure after stage')
        if action == 'delete':
            monkeypatch.setattr(credential_generations, 'remove', fail)
        else:
            monkeypatch.setattr(saved_login_results, 'audit', fail)
    def end_login():
        if action == 'delete':
            saved_logins.delete_login(login)
        else:
            saved_login_results.fill_failed('root', login)
    if rollback:
        with pytest.raises(RuntimeError, match='failure after stage'):
            end_login()
        assert saved_logins.get_login(login).status == saved_logins.STATUS_OK
    else:
        end_login()
    assert len(jobs) == 1
    assert records.fenced(profile)
    await jobs[0]
    clear.assert_awaited_once_with('ws://test', 'https://example.com')
    assert not records.fenced(profile)


def test_scope_commit_failure_keeps_pending_record(signout, monkeypatch):
    login, profile, scheduled = signout
    revision = choose(login, selection('root'))
    real = scope.write_transaction
    @contextmanager
    def fail(*args, **kwargs):
        with real(*args, **kwargs) as db:
            yield db
            raise RuntimeError('commit failed')
    monkeypatch.setattr(scope, 'write_transaction', fail)
    with pytest.raises(RuntimeError, match='commit failed'):
        choose(login, selection(), revision)
    assert scope.may_fill('root', login)
    assert 'example.com' in records.pending(profile)
    assert records.fenced(profile) and len(scheduled) == 1


def test_scope_journal_failure_raises_and_fences(signout, monkeypatch):
    login, profile, scheduled = signout
    revision = choose(login, selection('root'))
    def fail(*args, **kwargs):
        raise OSError('journal failed')
    monkeypatch.setattr(records, '_write', fail)
    with pytest.raises(OSError, match='journal failed'):
        choose(login, selection(), revision)
    assert records.fenced(profile) and not scheduled
