"""Invalidated approvals must not remain visible after cleanup fails."""
import pytest

from infra import saved_login_scope as fill_scope
from infra.database import get_db, write_transaction


@pytest.fixture
def world(isolated_db):
    db = get_db()
    for project in ('p', 'other-p'):
        db.execute('INSERT INTO projects (id,name,status,created_at,updated_at) VALUES (?,?,?,?,?)',
                   (project, project, 'active', 't', 't'))
    for thread, project in (('root', 'p'), ('other', 'other-p')):
        db.execute('INSERT INTO threads (id,user_id,title,project_id,created_at,updated_at) VALUES (?,?,?,?,?,?)',
                   (thread, 'person', thread, project, 't', 't'))
    db.commit()
    db.close()


def test_narrowing_cleanup_failure_hides_only_invalid_approvals(world, tmp_path, monkeypatch, capfd):
    from infra import credential_scope as scope, saved_login_fills as fills, saved_logins

    class FailingCleanup(dict):
        def __delitem__(self, key):
            raise RuntimeError('cleanup failed')

    monkeypatch.setattr('infra.config.STATE_ROOT', tmp_path / 'private')
    monkeypatch.setattr(fills, '_approvals', FailingCleanup())
    login = saved_logins.save_login(site='https://example.com', username='name',
                                    password='test-password-only', saved_by='person')
    selected = {'everyone': False, 'projects': [], 'outside': False, 'agents': ['root']}
    db = get_db()
    try:
        with write_transaction(db, scope='test_choice_listing') as conn:
            scope.set_selection(conn, 'login', login, selected, expected_revision=0)
        revision = scope.get(db, 'login', login)['revision']
        requests = {}
        for thread in ('root', 'other'):
            request = fills.request_fill(thread, login)
            requests[thread] = fills.approve_fill(request['id'], user_id='person', revision=request['revision'],
                                                  application_hash=request['application_hash'], duration_seconds=60)
        with pytest.raises(RuntimeError, match='cleanup failed'):
            fill_scope.change_scope('login', login, {**selected, 'agents': []}, expected_revision=revision)
        assert [row['id'] for row in fills.listed('person')] == [requests['other']['id']]
        with pytest.raises(fills.FillApprovalNotFound):
            fills.get(requests['root']['id'], user_id='person')
        assert fills.get(requests['other']['id'], user_id='person')['id'] == requests['other']['id']
        captured = capfd.readouterr()
        assert 'test-password-only' not in captured.out + captured.err
    finally:
        db.close()


def test_archived_project_narrowing_invalidates_grant_even_if_cleanup_fails(world, tmp_path, monkeypatch):
    from infra import credential_scope as scope, saved_login_fills as fills, saved_logins

    class FailingCleanup(dict):
        def __delitem__(self, key):
            raise RuntimeError('cleanup failed')

    monkeypatch.setattr('infra.config.STATE_ROOT', tmp_path / 'private')
    monkeypatch.setattr(fills, '_approvals', FailingCleanup())
    login = saved_logins.save_login(site='https://example.com', username='name',
                                    password='[REDACTED]', saved_by='person')
    selected = {'everyone': False, 'projects': ['p'], 'outside': False, 'agents': []}
    db = get_db()
    try:
        with write_transaction(db, scope='test_archived_grant') as conn:
            scope.set_selection(conn, 'login', login, selected, expected_revision=0)
        request = fills.request_fill('root', login)
        grant = fills.approve_fill(request['id'], user_id='person', revision=request['revision'],
                                   application_hash=request['application_hash'], duration_seconds=60)
        revision = scope.get(db, 'login', login)['revision']
        db.execute("UPDATE projects SET status='archived' WHERE id='p'")
        db.commit()
        with pytest.raises(RuntimeError, match='cleanup failed'):
            fill_scope.change_scope('login', login, {**selected, 'projects': []}, expected_revision=revision)
        db.execute("UPDATE projects SET status='active' WHERE id='p'")
        db.commit()
        assert not fill_scope.may_fill('root', login)
        with pytest.raises(fills.FillApprovalNotFound):
            fills.get(grant['id'], user_id='person')
    finally:
        db.close()


def test_failed_cleanup_refuses_grant_and_runs_unrelated_effect(world, tmp_path, monkeypatch):
    from infra import credential_generations, saved_login_fills as fills, saved_logins, write_effects

    monkeypatch.setattr('infra.config.STATE_ROOT', tmp_path / 'private')
    monkeypatch.setattr(fills, '_approvals', {})
    login = saved_logins.save_login(site='https://example.com', username='name',
                                    password='test-password-only', saved_by='person')
    request = fills.request_fill('root', login)
    fills.approve_fill(request['id'], user_id='person', revision=request['revision'],
                       application_hash=request['application_hash'], duration_seconds=60)
    events = []

    def fail_cleanup(_predicate, _cause):
        raise RuntimeError('cleanup failed')

    remove_generation = credential_generations.remove
    def remove_with_effect(db, kind, credential_id):
        write_effects.after_commit(db, lambda: events.append('unrelated effect'))
        return remove_generation(db, kind, credential_id)

    monkeypatch.setattr(fills, '_remove', fail_cleanup)
    monkeypatch.setattr(credential_generations, 'remove', remove_with_effect)
    saved_logins.delete_login(login)
    replacement = saved_logins.save_login(site='https://example.com', username='name',
                                          password='replacement-only', saved_by='person')
    assert events == ['unrelated effect']
    assert not fill_scope.may_fill('root', replacement)


def test_late_cleanup_does_not_end_new_request(world, tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    from infra import key_store, saved_item_fills, saved_login_fills as fills

    monkeypatch.setattr('infra.config.STATE_ROOT', tmp_path / 'private')
    monkeypatch.setattr(fills, '_approvals', {})
    key_store.add_entry('membership', 'Membership', '', added_by_thread_id=None, added_by_name=None)
    key_store.set_value('membership', 'test-value-only')
    old = saved_item_fills.request_item_fill('root', 'membership', 'https://example.com')
    entered, release = Event(), Event()
    original_remove = fills._remove

    def pause_cleanup(predicate, cause):
        entered.set()
        assert release.wait(5)
        return original_remove(predicate, cause)

    monkeypatch.setattr(fills, '_remove', pause_cleanup)
    with ThreadPoolExecutor(max_workers=1) as pool:
        clearing = pool.submit(key_store.clear_value, 'membership')
        try:
            assert entered.wait(5)
            key_store.set_value('membership', 'replacement-only')
            fresh = saved_item_fills.request_item_fill('root', 'membership', 'https://example.com')
            assert fresh['id'] != old['id']
        finally:
            release.set()
            clearing.result(timeout=5)
    assert fills.get(fresh['id'], user_id='person')['id'] == fresh['id']
