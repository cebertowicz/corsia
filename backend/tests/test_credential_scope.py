"""Credential standing scope belongs to the visible agent and survives restarts."""
import json

import pytest

from infra import saved_login_scope as fill_scope
from infra.database import get_db, write_transaction


@pytest.fixture
def world(isolated_db):
    db = get_db()
    db.execute("INSERT INTO projects (id,name,status,created_at,updated_at) VALUES (?,?,?,?,?)",
               ('p', 'Project', 'active', 't', 't'))
    db.execute("INSERT INTO projects (id,name,status,created_at,updated_at) VALUES (?,?,?,?,?)",
               ('other-p', 'Other', 'active', 't', 't'))
    for thread, project, parent in [('root', 'p', None), ('child', 'p', 'root'),
                                    ('other', 'other-p', None), ('outside', None, None)]:
        db.execute('INSERT INTO threads (id,user_id,title,project_id,spawned_by,created_at,updated_at) '
                   'VALUES (?,?,?,?,?,?,?)', (thread, 'person', thread, project, parent, 't', 't'))
    db.commit()
    db.close()


def test_not_chosen_chosen_empty_and_visible_root(world):
    from infra import credential_scope as scope
    db = get_db()
    assert scope.check(db, 'login', 'id', 'child').status == 'not_chosen'
    selection = {'everyone': False, 'projects': [], 'outside': False, 'agents': ['root']}
    with write_transaction(db, scope='test_scope') as conn:
        scope.set_selection(conn, 'login', 'id', selection, expected_revision=0)
    assert scope.check(db, 'login', 'id', 'child').status == 'inside'
    assert scope.check(db, 'login', 'id', 'other').status == 'outside'
    with write_transaction(db, scope='test_scope_empty') as conn:
        scope.set_selection(conn, 'login', 'id', {**selection, 'agents': []}, expected_revision=1)
    assert scope.check(db, 'login', 'id', 'child').status == 'outside'
    db.close()


def test_project_archive_and_item_site_are_independent(world):
    from infra import credential_scope as scope
    db = get_db()
    with write_transaction(db, scope='test_scope_project') as conn:
        scope.set_selection(conn, 'item', 'key', {'everyone': False, 'projects': ['p'],
                                                  'outside': False, 'agents': []}, expected_revision=0)
        scope.add_site(conn, 'key', 'root', 'https://example.com')
    assert scope.check(db, 'item', 'key', 'child', site='https://example.com').standing
    assert not scope.check(db, 'item', 'key', 'child', site='https://other.example').standing
    db.execute("UPDATE projects SET status='archived' WHERE id='p'")
    db.commit()
    assert scope.check(db, 'item', 'key', 'child', site='https://example.com').status == 'outside'
    db.execute("UPDATE projects SET status='active' WHERE id='p'")
    db.commit()
    assert scope.check(db, 'item', 'key', 'child', site='https://example.com').standing
    db.close()


def test_narrowing_marks_agents_in_archived_projects(world, tmp_path, monkeypatch):
    from infra import credential_scope as scope, saved_logins

    monkeypatch.setattr('infra.config.STATE_ROOT', tmp_path / 'private')
    db = get_db()
    login = saved_logins.save_login(site='https://example.com', username='example',
                                    password='test-value-only', saved_by='person', db=db)  # gitleaks:allow
    selected = {'everyone': False, 'projects': ['p'], 'outside': False, 'agents': []}
    with write_transaction(db, scope='test_archived_scope') as conn:
        scope.set_selection(conn, 'login', login, selected, expected_revision=0)
        revision = scope.get(conn, 'login', login)['revision']
        conn.execute("UPDATE projects SET status='archived' WHERE id='p'")
        scope.set_selection(conn, 'login', login, {**selected, 'projects': []}, expected_revision=revision)
    marker = db.execute("SELECT revision FROM credential_scope_removals "
                        "WHERE kind='login' AND credential_id=? AND agent_id='root'", (login,)).fetchone()
    assert marker is not None
    db.close()


def test_narrowing_removes_sites_only_for_agents_losing_scope(world):
    from infra import credential_scope as scope
    db = get_db()
    both = {'everyone': False, 'projects': [], 'outside': False, 'agents': ['root', 'other']}
    with write_transaction(db, scope='test_site_grants') as conn:
        scope.set_selection(conn, 'item', 'key', both, expected_revision=0)
        scope.add_site(conn, 'key', 'root', 'https://example.com')
        scope.add_site(conn, 'key', 'other', 'https://example.com')
        scope.set_selection(conn, 'item', 'key', {**both, 'agents': ['other']}, expected_revision=3)
        scope.set_selection(conn, 'item', 'key', both, expected_revision=4)
    assert not scope.check(db, 'item', 'key', 'root', site='https://example.com').standing
    assert scope.check(db, 'item', 'key', 'other', site='https://example.com').standing
    db.close()


def test_login_scope_allows_visible_root_and_child_but_not_other_person(world, tmp_path, monkeypatch):
    from infra import credential_scope as scope, saved_login_fills as fills, saved_logins
    monkeypatch.setattr('infra.config.STATE_ROOT', tmp_path / 'private')
    monkeypatch.setattr(fills, '_approvals', {})
    login = saved_logins.save_login(site='https://example.com', username='name',
                                    password='test-value-only', saved_by='person')
    db = get_db()
    db.execute("INSERT INTO threads (id,user_id,title,created_at,updated_at) VALUES (?,?,?,?,?)",
               ('foreign', 'another-person', 'Foreign', 't', 't'))
    db.commit()
    with write_transaction(db, scope='test_login_scope') as conn:
        scope.set_selection(conn, 'login', login,
                            {'everyone': False, 'projects': [], 'outside': False, 'agents': ['root']},
                            expected_revision=0)
    assert fill_scope.may_fill('root', login)
    assert fill_scope.may_fill('child', login)
    assert not fill_scope.may_fill('other', login)
    assert not fill_scope.may_fill('foreign', login)
    db.close()


def test_narrowing_ends_only_grants_and_requests_of_agents_losing_scope(world, tmp_path, monkeypatch):
    from infra import credential_scope as scope, saved_login_fills as fills, saved_logins
    monkeypatch.setattr('infra.config.STATE_ROOT', tmp_path / 'private')
    monkeypatch.setattr(fills, '_approvals', {})
    login = saved_logins.save_login(site='https://example.com', username='name',
                                    password='test-value-only', saved_by='person')
    selection = {'everyone': False, 'projects': [], 'outside': False, 'agents': ['root']}
    db = get_db()
    with write_transaction(db, scope='test_choice_before_narrow') as conn:
        scope.set_selection(conn, 'login', login, selection, expected_revision=0)
    revision = scope.get(db, 'login', login)['revision']
    for thread in ('root', 'other'):
        request = fills.request_fill(thread, login)
        fills.approve_fill(request['id'], user_id='person', revision=request['revision'],
                           application_hash=request['application_hash'], duration_seconds=60)
    pending = fills.request_fill('child', login)
    fill_scope.change_scope('login', login, {**selection, 'agents': []}, expected_revision=revision)
    assert not fill_scope.may_fill('root', login)
    assert fill_scope.may_fill('other', login)
    with pytest.raises(fills.FillApprovalNotFound):
        fills.get(pending['id'], user_id='person')
    db.close()


def test_narrowing_still_blocks_removed_grant_when_cleanup_fails(world, tmp_path, monkeypatch, capfd):
    from infra import credential_scope as scope, saved_login_fills as fills, saved_logins

    class FailingCleanup(dict):
        def __delitem__(self, key):
            raise RuntimeError('cleanup failed')

    monkeypatch.setattr('infra.config.STATE_ROOT', tmp_path / 'private')
    monkeypatch.setattr(fills, '_approvals', FailingCleanup())
    login = saved_logins.save_login(site='https://example.com', username='name',
                                    password='test-password-only', saved_by='person')
    selection = {'everyone': False, 'projects': [], 'outside': False, 'agents': ['root']}
    db = get_db()
    with write_transaction(db, scope='test_choice_failure') as conn:
        scope.set_selection(conn, 'login', login, selection, expected_revision=0)
    revision = scope.get(db, 'login', login)['revision']
    for thread in ('root', 'other'):
        request = fills.request_fill(thread, login)
        fills.approve_fill(request['id'], user_id='person', revision=request['revision'],
                           application_hash=request['application_hash'], duration_seconds=60)
    with pytest.raises(RuntimeError, match='cleanup failed'):
        fill_scope.change_scope('login', login, {**selection, 'agents': []}, expected_revision=revision)
    assert not fill_scope.may_fill('root', login)
    assert fill_scope.may_fill('other', login)
    monkeypatch.setattr(fills, '_approvals', dict(fills._approvals))
    request = fills.request_fill('root', login)
    assert request['state'] == fills.AWAITING_USER
    fills.approve_fill(request['id'], user_id='person', revision=request['revision'],
                       application_hash=request['application_hash'], duration_seconds=60)
    assert fill_scope.may_fill('root', login)
    captured = capfd.readouterr()
    assert 'test-password-only' not in captured.out + captured.err
    db.close()


def test_item_readd_needs_fresh_grant_and_recreation_orders_markers(world, tmp_path, monkeypatch):
    from infra import credential_scope as scope, key_store, saved_item_fills, saved_login_fills as fills

    class FailingCleanup(dict):
        def __delitem__(self, key):
            raise RuntimeError('cleanup failed')

    monkeypatch.setattr('infra.config.STATE_ROOT', tmp_path / 'private')
    monkeypatch.setattr(fills, '_approvals', FailingCleanup())
    key_store.add_entry('membership', 'Membership', '', added_by_thread_id=None, added_by_name=None)
    key_store.set_value('membership', 'test-value-only')
    selection = {'everyone': False, 'projects': [], 'outside': False, 'agents': ['root']}
    db = get_db()
    with write_transaction(db, scope='test_item_readd_choice') as conn:
        scope.set_selection(conn, 'item', 'membership', selection, expected_revision=0)
    revision = scope.get(db, 'item', 'membership')['revision']
    request = saved_item_fills.request_item_fill('root', 'membership', 'https://example.com')
    fills.approve_fill(request['id'], user_id='person', revision=request['revision'],
                       application_hash=request['application_hash'], duration_seconds=60)
    with pytest.raises(RuntimeError, match='cleanup failed'):
        fill_scope.change_scope('item', 'membership', {**selection, 'agents': []}, expected_revision=revision)
    old_marker = db.execute("SELECT revision FROM credential_scope_removals WHERE kind='item' "
                            "AND credential_id='membership' AND agent_id='root'").fetchone()[0]
    monkeypatch.setattr(fills, '_approvals', dict(fills._approvals))
    revision = scope.get(db, 'item', 'membership')['revision']
    fill_scope.change_scope('item', 'membership', selection, expected_revision=revision)
    assert saved_item_fills.granted_site('root', 'membership', site='https://example.com') is None
    request = saved_item_fills.request_item_fill('root', 'membership', 'https://example.com')
    fills.approve_fill(request['id'], user_id='person', revision=request['revision'],
                       application_hash=request['application_hash'], duration_seconds=60)
    assert saved_item_fills.granted_site('root', 'membership', site='https://example.com') == 'https://example.com'
    key_store.remove_entry('membership')
    key_store.add_entry('membership', 'Membership', '', added_by_thread_id=None, added_by_name=None)
    key_store.set_value('membership', 'replacement-only')
    with write_transaction(db, scope='test_recreated_choice') as conn:
        scope.set_selection(conn, 'item', 'membership', selection, expected_revision=0)
    revision = scope.get(db, 'item', 'membership')['revision']
    fill_scope.change_scope('item', 'membership', {**selection, 'agents': []}, expected_revision=revision)
    new_marker = db.execute("SELECT revision FROM credential_scope_removals WHERE kind='item' "
                            "AND credential_id='membership' AND agent_id='root'").fetchone()[0]
    assert new_marker > old_marker
    db.close()


def test_pending_request_cannot_be_approved_after_failed_narrowing_cleanup(world, tmp_path, monkeypatch):
    from infra import credential_scope as scope, saved_login_fills as fills, saved_logins

    class FailingCleanup(dict):
        def __delitem__(self, key):
            raise RuntimeError('cleanup failed')

    monkeypatch.setattr('infra.config.STATE_ROOT', tmp_path / 'private')
    monkeypatch.setattr(fills, '_approvals', FailingCleanup())
    login = saved_logins.save_login(site='https://example.com', username='name',
                                    password='test-password-only', saved_by='person')
    selection = {'everyone': False, 'projects': [], 'outside': False, 'agents': ['root']}
    db = get_db()
    with write_transaction(db, scope='test_pending_choice') as conn:
        scope.set_selection(conn, 'login', login, selection, expected_revision=0)
    revision = scope.get(db, 'login', login)['revision']
    request = fills.request_fill('child', login)
    with pytest.raises(RuntimeError, match='cleanup failed'):
        fill_scope.change_scope('login', login, {**selection, 'agents': []}, expected_revision=revision)
    with pytest.raises(fills.FillApprovalError):
        fills.approve_fill(request['id'], user_id='person', revision=request['revision'],
                           application_hash=request['application_hash'], duration_seconds=60)
    assert not fill_scope.may_fill('child', login)
    db.close()


def test_approval_racing_narrowing_cannot_revive_request(world, tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    from infra import credential_scope as scope, saved_login_fills as fills, saved_logins

    class FailingCleanup(dict):
        def __delitem__(self, key):
            raise RuntimeError('cleanup failed')

    monkeypatch.setattr('infra.config.STATE_ROOT', tmp_path / 'private')
    monkeypatch.setattr(fills, '_approvals', FailingCleanup())
    login = saved_logins.save_login(site='https://example.com', username='name',
                                    password='test-password-only', saved_by='person')
    selection = {'everyone': False, 'projects': [], 'outside': False, 'agents': ['root']}
    db = get_db()
    with write_transaction(db, scope='test_racing_choice') as conn:
        scope.set_selection(conn, 'login', login, selection, expected_revision=0)
    revision = scope.get(db, 'login', login)['revision']
    request = fills.request_fill('root', login)
    entered, release, approving = Event(), Event(), Event()
    original = scope._mark_removed

    def pause_marker(*args):
        original(*args)
        entered.set()
        assert release.wait(5)

    def approve():
        approving.set()
        return fills.approve_fill(request['id'], user_id='person', revision=request['revision'],
                                  application_hash=request['application_hash'], duration_seconds=60)

    monkeypatch.setattr(scope, '_mark_removed', pause_marker)
    with ThreadPoolExecutor(max_workers=2) as pool:
        narrow = pool.submit(fill_scope.change_scope, 'login', login, {**selection, 'agents': []},
                             expected_revision=revision)
        assert entered.wait(5)
        approval = pool.submit(approve)
        try:
            assert approving.wait(5)
            assert not approval.done()
        finally:
            release.set()
        with pytest.raises(RuntimeError, match='cleanup failed'):
            narrow.result(timeout=5)
        with pytest.raises(fills.FillApprovalError):
            approval.result(timeout=5)
    assert not fill_scope.may_fill('root', login)
    db.close()


def test_stale_request_cannot_restore_an_older_choice(world, tmp_path, monkeypatch):
    from infra import saved_login_fills as fills, saved_logins
    monkeypatch.setattr('infra.config.STATE_ROOT', tmp_path / 'private')
    monkeypatch.setattr(fills, '_approvals', {})
    login = saved_logins.save_login(site='https://example.com', username='name',
                                    password='test-value-only', saved_by='person')
    request = fills.request_fill('other', login)
    selected = {'everyone': False, 'projects': [], 'outside': False, 'agents': ['root']}
    fill_scope.change_scope('login', login, selected, expected_revision=0)
    with pytest.raises(fills.FillApprovalError):
        fills.approve_fill(request['id'], user_id='person', revision=request['revision'],
                           application_hash=request['application_hash'], until_revoked=True)
    assert not fill_scope.may_fill('other', login)
    assert fill_scope.may_fill('root', login)


def test_standing_approval_cannot_add_agent_after_project_archive(world, tmp_path, monkeypatch):
    from infra import credential_scope as scope, saved_login_fills as fills, saved_logins

    monkeypatch.setattr('infra.config.STATE_ROOT', tmp_path / 'private')
    monkeypatch.setattr(fills, '_approvals', {})
    login = saved_logins.save_login(site='https://example.com', username='name',
                                    password='[REDACTED]', saved_by='person')
    request = fills.request_fill('root', login)
    db = get_db()
    try:
        db.execute("UPDATE projects SET status='archived' WHERE id='p'")
        db.commit()
        with pytest.raises(fills.FillApprovalError):
            fills.approve_fill(request['id'], user_id='person', revision=request['revision'],
                               application_hash=request['application_hash'], until_revoked=True)
        assert scope.get(db, 'login', login) is None
    finally:
        db.close()


def test_standing_approval_persists_for_visible_root(world, tmp_path, monkeypatch):
    from infra import saved_login_fills as fills, saved_logins
    monkeypatch.setattr('infra.config.STATE_ROOT', tmp_path / 'private')
    monkeypatch.setattr(fills, '_approvals', {})
    login = saved_logins.save_login(site='https://example.com', username='name',
                                    password='test-value-only', saved_by='person')
    request = fills.request_fill('child', login)
    fills.approve_fill(request['id'], user_id='person', revision=request['revision'],
                       application_hash=request['application_hash'], until_revoked=True)
    fills._approvals.clear()
    assert fill_scope.may_fill('root', login)
    assert fill_scope.may_fill('child', login)
    assert not fill_scope.may_fill('other', login)


def test_human_standing_approval_adds_visible_root_and_item_site(world):
    from infra import credential_scope as scope
    db = get_db()
    with write_transaction(db, scope='test_human_standing') as conn:
        scope.add_standing(conn, 'item', 'key', 'child', 'https://example.com', expected_revision=0)
    assert scope.get(db, 'item', 'key')['selection']['agents'] == ['root']
    assert scope.check(db, 'item', 'key', 'child', site='https://example.com').standing
    assert not scope.check(db, 'item', 'key', 'child', site='https://other.example').standing
    with pytest.raises(scope.ScopeConflict):
        with write_transaction(db, scope='test_human_stale') as conn:
            scope.add_standing(conn, 'item', 'key', 'other', 'https://example.com', expected_revision=0)
    assert scope.check(db, 'item', 'key', 'other').status == 'outside'
    db.close()


def test_script_use_respects_chosen_scope_and_legacy_scope(world, tmp_path, monkeypatch):
    from automation.script_items import ItemUse, ItemsUnavailable, check_use
    from infra import credential_scope as scope, saved_logins
    monkeypatch.setattr('infra.config.STATE_ROOT', tmp_path / 'private')
    login = saved_logins.save_login(site='https://example.com', username='name',
                                    password='test-value-only', saved_by='person')
    use = ItemUse(None, login, 'Login', 'example.com')
    check_use('other', use)  # legacy approvals remain usable until a choice is made
    db = get_db()
    with write_transaction(db, scope='test_script_choice') as conn:
        scope.set_selection(conn, 'login', login,
                            {'everyone': False, 'projects': [], 'outside': False, 'agents': ['root']},
                            expected_revision=0)
    check_use('child', use)
    with pytest.raises(ItemsUnavailable):
        check_use('other', use)
    db.close()


def test_script_and_command_admission_explain_outside_scope(world, tmp_path, monkeypatch):
    from automation import script_items
    from host_access import command_items
    from infra import credential_scope as scope, key_store
    monkeypatch.setattr('infra.config.STATE_ROOT', tmp_path / 'private')
    key_store.add_entry('membership', 'Membership', '', added_by_thread_id=None, added_by_name=None)
    key_store.set_value('membership', 'test-value-only')
    db = get_db()
    with write_transaction(db, scope='test_admission_choice') as conn:
        scope.set_selection(conn, 'item', 'membership',
                            {'everyone': False, 'projects': [], 'outside': False, 'agents': ['root']},
                            expected_revision=0)
    expected = "Membership isn't available to other. The person can add that agent under Where it works in Credentials."
    with pytest.raises(ValueError, match=__import__('re').escape(expected)):
        script_items.declared('other', [{'name': 'membership', 'given': True}], authenticated=True)
    with pytest.raises(ValueError, match=__import__('re').escape(expected)):
        command_items.declared('other', ['membership'])
    db.close()


def test_provider_item_remains_available_at_script_and_command_admission(world, tmp_path, monkeypatch):
    from automation import script_items
    from host_access import command_items
    from infra import credential_scope as scope, key_store

    monkeypatch.setattr('infra.config.STATE_ROOT', tmp_path / 'private')
    key_store.set_managed_value('provider-openai', 'test-provider-value')
    db = get_db()
    with write_transaction(db, scope='test_provider_choice') as conn:
        scope.set_selection(conn, 'item', 'provider-openai',
                            {'everyone': False, 'projects': [], 'outside': False, 'agents': []},
                            expected_revision=0)
    assert script_items.declared('root', [{'name': 'provider-openai', 'given': True}], authenticated=True)
    assert command_items.declared('root', ['provider-openai'])
    db.close()


@pytest.mark.parametrize('reader', ['script_given', 'command', 'script_proxy'])
@pytest.mark.parametrize('concurrent_change', [False, True])
def test_narrowing_serializes_with_actual_item_read(world, tmp_path, monkeypatch, reader, concurrent_change):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    from automation import script_item_given, script_item_proxy
    from automation.script_items import ItemUse, RunItems
    from infra import credential_scope as scope, key_store, saved_items

    monkeypatch.setattr('infra.config.STATE_ROOT', tmp_path / 'private')
    key_store.add_entry('membership', 'Membership', '', added_by_thread_id=None, added_by_name=None)
    key_store.set_value('membership', 'test-value-only')
    allowed = {'everyone': False, 'projects': [], 'outside': False, 'agents': ['root']}
    db = get_db()
    with write_transaction(db, scope='test_read_choice') as conn:
        scope.set_selection(conn, 'item', 'membership', allowed, expected_revision=0)
    revision = scope.get(db, 'item', 'membership')['revision']
    entered, release, narrowing, narrowed = Event(), Event(), Event(), Event()
    original = saved_items.item_value_for_fill

    def paused_read(name, *, db=None):
        entered.set()
        assert release.wait(5)
        return original(name, db=db)

    monkeypatch.setattr(saved_items, 'item_value_for_fill', paused_read)
    monkeypatch.setattr(script_item_given, '_lease_live', lambda run: True)
    use = ItemUse('membership', None, 'Membership', 'example.com' if reader == 'script_proxy' else None)
    run = RunItems('root', None if reader == 'command' else 'script', (use,),
                   lease_id='lease' if reader == 'command' else None)

    def read():
        if reader == 'script_proxy':
            return script_item_proxy._values(run, {('item', 'membership'): use})
        return script_item_given._give(run, 'membership')

    def narrow():
        narrowing.set()
        with write_transaction(None, scope='test_concurrent_narrow') as conn:
            scope.set_selection(conn, 'item', 'membership', {**allowed, 'agents': []}, expected_revision=revision)
        narrowed.set()

    with ThreadPoolExecutor(max_workers=2) as pool:
        pending_read = pool.submit(read)
        assert entered.wait(5)
        try:
            if concurrent_change:
                pending_narrow = pool.submit(narrow)
                assert narrowing.wait(5)
                assert narrowed.wait(5)
                pending_narrow.result(timeout=5)
        finally:
            release.set()
        if not concurrent_change:
            assert 'test-value-only' in str(pending_read.result(timeout=5))
        elif reader == 'script_proxy':
            with pytest.raises(script_item_proxy._Refused):
                pending_read.result(timeout=5)
        else:
            result = pending_read.result(timeout=5)
            assert 'error' in result
            assert 'test-value-only' not in str(result)
    db.close()


def test_request_creation_serializes_with_narrowing(world, tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event, current_thread
    from infra import credential_scope as scope, saved_login_fills as fills, saved_logins

    monkeypatch.setattr('infra.config.STATE_ROOT', tmp_path / 'private')
    monkeypatch.setattr(fills, '_approvals', {})
    login = saved_logins.save_login(site='https://example.com', username='name',
                                    password='test-password-only', saved_by='person')
    allowed = {'everyone': False, 'projects': [], 'outside': False, 'agents': ['root']}
    db = get_db()
    with write_transaction(db, scope='test_request_choice') as conn:
        scope.set_selection(conn, 'login', login, allowed, expected_revision=0)
    revision = scope.get(db, 'login', login)['revision']
    entered, release, started, narrowed = Event(), Event(), Event(), Event()
    original = scope.get

    def paused_get(conn, kind, credential_id):
        result = original(conn, kind, credential_id)
        if current_thread().name.startswith('request-test') and not entered.is_set():
            entered.set()
            assert release.wait(5)
        return result

    monkeypatch.setattr(scope, 'get', paused_get)

    def narrow():
        started.set()
        fill_scope.change_scope('login', login, {**allowed, 'agents': []}, expected_revision=revision)
        narrowed.set()

    with ThreadPoolExecutor(max_workers=1, thread_name_prefix='request-test') as requests, \
            ThreadPoolExecutor(max_workers=1) as mutations:
        request = requests.submit(fills.request_fill, 'root', login)
        assert entered.wait(5)
        change = mutations.submit(narrow)
        try:
            assert started.wait(5)
            assert not narrowed.wait(0.2)
        finally:
            release.set()
        request.result(timeout=5)
        change.result(timeout=5)
    assert fills.listed('person') == []
    db.close()


def test_rejected_login_resave_cannot_revive_grant_before_cleanup(world, tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    from infra import saved_login_fills as fills, saved_login_results, saved_logins

    monkeypatch.setattr('infra.config.STATE_ROOT', tmp_path / 'private')
    monkeypatch.setattr(fills, '_approvals', {})
    login = saved_logins.save_login(site='https://example.com', username='name',
                                    password='test-password-only', saved_by='person')
    request = fills.request_fill('root', login)
    fills.approve_fill(request['id'], user_id='person', revision=request['revision'],
                       application_hash=request['application_hash'], duration_seconds=60)
    entered, release = Event(), Event()
    original = saved_login_results._record

    def pause_after_record(*args, **kwargs):
        result = original(*args, **kwargs)
        entered.set()
        assert release.wait(5)
        return result

    monkeypatch.setattr(saved_login_results, '_record', pause_after_record)
    with ThreadPoolExecutor(max_workers=1) as pool:
        rejected = pool.submit(saved_login_results.fill_failed, 'root', login)
        try:
            assert entered.wait(5)
            assert saved_logins.save_login(site='https://example.com', username='name',
                                           password='replacement-only', saved_by='person') == login
            assert not fill_scope.may_fill('root', login)
        finally:
            release.set()
            rejected.result(timeout=5)


def test_rejected_login_rollback_preserves_timed_grant(world, tmp_path, monkeypatch):
    from infra import saved_login_fills as fills, saved_login_results, saved_logins

    monkeypatch.setattr('infra.config.STATE_ROOT', tmp_path / 'private')
    monkeypatch.setattr(fills, '_approvals', {})
    login = saved_logins.save_login(site='https://example.com', username='name',
                                    password='test-password-only', saved_by='person')
    request = fills.request_fill('root', login)
    fills.approve_fill(request['id'], user_id='person', revision=request['revision'],
                       application_hash=request['application_hash'], duration_seconds=60)

    def fail_audit(*args, **kwargs):
        raise RuntimeError('audit failed')

    monkeypatch.setattr(saved_login_results, 'audit', fail_audit)
    with pytest.raises(RuntimeError, match='audit failed'):
        saved_login_results.fill_failed('root', login)
    assert saved_logins.get_login(login).status == saved_logins.STATUS_OK
    assert fill_scope.may_fill('root', login)


@pytest.mark.parametrize('change', ['login_rejected', 'login_deleted', 'item_cleared', 'item_deleted'])
def test_recreated_credential_cannot_use_grant_when_cleanup_fails(world, tmp_path, monkeypatch, change):
    from infra import key_store, saved_item_fills, saved_login_fills as fills, saved_login_results, saved_logins

    class FailingCleanup(dict):
        def __delitem__(self, key):
            raise RuntimeError('cleanup failed')

    monkeypatch.setattr('infra.config.STATE_ROOT', tmp_path / 'private')
    monkeypatch.setattr(fills, '_approvals', FailingCleanup())
    if change.startswith('login'):
        credential = saved_logins.save_login(site='https://example.com', username='name',
                                             password='test-password-only', saved_by='person')
        request = fills.request_fill('root', credential)
    else:
        credential = 'membership'
        key_store.add_entry(credential, 'Membership', '', added_by_thread_id=None, added_by_name=None)
        key_store.set_value(credential, 'test-value-only')
        request = saved_item_fills.request_item_fill('root', credential, 'https://example.com')
    fills.approve_fill(request['id'], user_id='person', revision=request['revision'],
                       application_hash=request['application_hash'], duration_seconds=60)
    if change == 'login_rejected':
        saved_login_results.fill_failed('root', credential)
    elif change == 'login_deleted':
        saved_logins.delete_login(credential)
    elif change == 'item_cleared':
        key_store.clear_value(credential)
    else:
        key_store.remove_entry(credential)
    if change.startswith('login'):
        current = saved_logins.save_login(site='https://example.com', username='name',
                                           password='replacement-only', saved_by='person')
        assert (current == credential) == (change == 'login_rejected')
        assert not fill_scope.may_fill('root', current)
    else:
        if change == 'item_deleted':
            key_store.add_entry(credential, 'Membership', '', added_by_thread_id=None, added_by_name=None)
        key_store.set_value(credential, 'replacement-only')
        assert saved_item_fills.granted_site('root', credential, site='https://example.com') is None


def test_login_deletion_ends_timed_grant_only_on_commit(world, tmp_path, monkeypatch):
    import asyncio
    from unittest.mock import AsyncMock
    from host_access import browser_grant_cleanup as cleanup, browser_grant_effects as effects, browser_grant_records as records
    from infra import credential_generations, saved_login_fills as fills, saved_logins
    from tests.test_browser_grant_cleanup import owner, runtime

    monkeypatch.setattr('infra.config.STATE_ROOT', tmp_path / 'private')
    monkeypatch.setattr(fills, '_approvals', {})
    login = saved_logins.save_login(site='https://example.com', username='name',
                                    password='test-password-only', saved_by='person')
    fill_scope.change_scope('login', login, {'everyone': False, 'projects': [], 'outside': False, 'agents': ['root']},
                            expected_revision=0)
    request = fills.request_fill('root', login)
    fills.approve_fill(request['id'], user_id='person', revision=request['revision'],
                       application_hash=request['application_hash'], duration_seconds=60)
    profile = effects.owner_profile('person')
    parent = owner(runtime(profile))
    monkeypatch.setattr(cleanup.browser_site_clear, 'clear', AsyncMock())
    async def run_clear(target, domain, cause):
        await cleanup.clear_running(parent, target, domain, cause)
    monkeypatch.setattr(effects, '_clear', run_clear)
    monkeypatch.setattr(effects.app_loop, 'submit', asyncio.run)
    def fail(*args, **kwargs):
        raise RuntimeError('abort deletion')
    with monkeypatch.context() as failure:
        failure.setattr(credential_generations, 'remove', fail)
        with pytest.raises(RuntimeError, match='abort deletion'):
            saved_logins.delete_login(login)
    assert fill_scope.may_fill('root', login)
    assert not records.fenced(profile)
    saved_logins.delete_login(login)
    assert fills.listed('person') == []
    assert not fill_scope.may_fill('root', login)


def test_rolled_back_item_deletion_preserves_timed_grant(world, tmp_path, monkeypatch):
    from infra import key_store, saved_item_fills, saved_login_fills as fills

    monkeypatch.setattr('infra.config.STATE_ROOT', tmp_path / 'private')
    monkeypatch.setattr(fills, '_approvals', {})
    key_store.add_entry('membership', 'Membership', '', added_by_thread_id=None, added_by_name=None)
    key_store.set_value('membership', 'test-value-only')
    request = saved_item_fills.request_item_fill('root', 'membership', 'https://example.com')
    fills.approve_fill(request['id'], user_id='person', revision=request['revision'],
                       application_hash=request['application_hash'], duration_seconds=60)
    with pytest.raises(RuntimeError, match='abort deletion'):
        with write_transaction(None, scope='test_rollback_item_delete') as db:
            key_store.remove_entry('membership', db=db)
            raise RuntimeError('abort deletion')
    assert saved_item_fills.granted_site('root', 'membership', site='https://example.com') == 'https://example.com'


def test_recreated_item_cannot_use_old_grant_before_delete_cleanup(world, tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event, current_thread
    from infra import key_store, key_store_values, saved_item_fills, saved_login_fills as fills

    monkeypatch.setattr('infra.config.STATE_ROOT', tmp_path / 'private')
    monkeypatch.setattr(fills, '_approvals', {})
    key_store.add_entry('membership', 'Membership', '', added_by_thread_id=None, added_by_name=None)
    key_store.set_value('membership', 'test-value-only')
    request = saved_item_fills.request_item_fill('root', 'membership', 'https://example.com')
    fills.approve_fill(request['id'], user_id='person', revision=request['revision'],
                       application_hash=request['application_hash'], duration_seconds=60)
    entered, release = Event(), Event()
    original = key_store_values.sweep

    def paused_cleanup(conn=None):
        if current_thread().name.startswith('delete-test'):
            entered.set()
            assert release.wait(5)
        return original(conn)

    monkeypatch.setattr(key_store_values, 'sweep', paused_cleanup)
    with ThreadPoolExecutor(max_workers=1, thread_name_prefix='delete-test') as pool:
        deletion = pool.submit(key_store.remove_entry, 'membership')
        assert entered.wait(5)
        try:
            key_store.add_entry('membership', 'Membership', '', added_by_thread_id=None, added_by_name=None)
            key_store.set_value('membership', 'replacement-value-only')
            assert saved_item_fills.granted_site('root', 'membership', site='https://example.com') is None
            new_request = saved_item_fills.request_item_fill('root', 'membership', 'https://example.com')
        finally:
            release.set()
        deletion.result(timeout=5)
    assert fills.get(new_request['id'], user_id='person')['state'] == fills.AWAITING_USER


def test_deleted_item_recreated_with_same_name_has_no_inherited_choice(world, tmp_path, monkeypatch):
    from infra import credential_scope as scope, key_store, saved_item_fills, saved_login_fills as fills
    monkeypatch.setattr('infra.config.STATE_ROOT', tmp_path / 'private')
    monkeypatch.setattr(fills, '_approvals', {})
    key_store.add_entry('membership', 'Membership', '', added_by_thread_id=None, added_by_name=None)
    key_store.set_value('membership', 'test-value-only')
    request = saved_item_fills.request_item_fill('root', 'membership', 'https://example.com')
    fills.approve_fill(request['id'], user_id='person', revision=request['revision'],
                       application_hash=request['application_hash'], until_revoked=True)
    key_store.remove_entry('membership')
    db = get_db()
    assert scope.get(db, 'item', 'membership') is None
    assert db.execute('SELECT 1 FROM credential_item_sites WHERE credential_id=?', ('membership',)).fetchone() is None
    db.close()
    key_store.add_entry('membership', 'Membership', '', added_by_thread_id=None, added_by_name=None)
    key_store.set_value('membership', 'replacement-value-only')
    assert saved_item_fills.granted_site('root', 'membership', site='https://example.com') is None


def test_item_request_for_a_new_site_does_not_reuse_another_site(world, tmp_path, monkeypatch):
    from infra import key_store, saved_item_fills, saved_login_fills as fills
    monkeypatch.setattr('infra.config.STATE_ROOT', tmp_path / 'private')
    monkeypatch.setattr(fills, '_approvals', {})
    key_store.add_entry('membership', 'Membership', '', added_by_thread_id=None, added_by_name=None)
    key_store.set_value('membership', 'test-value-only')
    first = saved_item_fills.request_item_fill('root', 'membership', 'https://example.com')
    second = saved_item_fills.request_item_fill('root', 'membership', 'https://other.example')
    assert first['id'] != second['id']
    assert second['site'] == 'https://other.example'


def test_item_standing_only_covers_the_approved_site_and_visible_agent(world, tmp_path, monkeypatch):
    from infra import key_store, saved_item_fills, saved_login_fills as fills
    monkeypatch.setattr('infra.config.STATE_ROOT', tmp_path / 'private')
    monkeypatch.setattr(fills, '_approvals', {})
    key_store.add_entry('membership', 'Membership', '', added_by_thread_id=None, added_by_name=None)
    key_store.set_value('membership', 'test-value-only')
    request = saved_item_fills.request_item_fill('child', 'membership', 'https://example.com')
    fills.approve_fill(request['id'], user_id='person', revision=request['revision'],
                       application_hash=request['application_hash'], until_revoked=True)
    fills._approvals.clear()
    assert saved_item_fills.granted_site('root', 'membership', site='https://example.com') == 'https://example.com'
    assert saved_item_fills.granted_site('child', 'membership', site='https://example.com') == 'https://example.com'
    assert saved_item_fills.granted_site('child', 'membership', site='https://other.example') is None
    assert saved_item_fills.granted_site('other', 'membership', site='https://example.com') is None


def test_deleting_selected_agent_keeps_choice_and_removes_site(world):
    from infra import credential_scope as scope
    db = get_db()
    selection = {'everyone': False, 'projects': [], 'outside': False, 'agents': ['root']}
    with write_transaction(db, scope='test_delete_selection') as conn:
        scope.set_selection(conn, 'item', 'key', selection, expected_revision=0)
        scope.add_site(conn, 'key', 'root', 'https://example.com')
        scope.remove_agent(conn, 'root')
    assert scope.get(db, 'item', 'key')['selection']['agents'] == []
    assert scope.check(db, 'item', 'key', 'root').status == 'outside'
    assert db.execute('SELECT COUNT(*) FROM credential_item_sites').fetchone()[0] == 0
    db.close()


def test_stale_selection_cannot_overwrite_newer_choice(world):
    from infra import credential_scope as scope
    db = get_db()
    selected = {'everyone': False, 'projects': [], 'outside': False, 'agents': ['root']}
    with write_transaction(db, scope='test_first_selection') as conn:
        scope.set_selection(conn, 'login', 'id', selected, expected_revision=0)
    with pytest.raises(scope.ScopeConflict):
        with write_transaction(db, scope='test_stale_selection') as conn:
            scope.set_selection(conn, 'login', 'id', {**selected, 'agents': []}, expected_revision=0)
    assert scope.check(db, 'login', 'id', 'root').status == 'inside'
    db.close()


def test_scope_validation_rejects_invalid_shapes(world):
    from infra import credential_scope as scope
    db = get_db()
    with pytest.raises(ValueError):
        with write_transaction(db, scope='test_bad_scope') as conn:
            scope.set_selection(conn, 'item', 'key', {'everyone': True, 'projects': ['p'],
                                                      'outside': False, 'agents': []}, expected_revision=0)
    db.close()
