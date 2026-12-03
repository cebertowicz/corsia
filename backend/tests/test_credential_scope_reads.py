"""The final login read and a scope change must have one transaction order."""
from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest

from host_access import browser_login_fill
from infra import credential_scope, saved_login_fills, saved_logins
from infra.database import get_db, write_transaction


def test_narrowing_that_wins_prevents_the_actual_private_read(isolated_db, tmp_path, monkeypatch):
    monkeypatch.setattr('infra.config.STATE_ROOT', tmp_path / 'private')
    monkeypatch.setattr(saved_login_fills, '_approvals', {})
    db = get_db()
    db.execute('INSERT INTO threads (id,user_id,title,created_at,updated_at) VALUES (?,?,?,?,?)',
               ('agent', 'person', 'Agent', 't', 't'))
    db.execute('INSERT INTO threads (id,user_id,title,spawned_by,created_at,updated_at) VALUES (?,?,?,?,?,?)',
               ('child', 'person', 'Worker', 'agent', 't', 't'))
    db.commit()
    login = saved_logins.save_login(site='https://example.com', username='example',
                                    password='test-value-only', saved_by='person', db=db)
    selection = {'everyone': False, 'projects': [], 'outside': False, 'agents': ['agent']}
    with write_transaction(db, scope='test_scope_initial') as conn:
        credential_scope.set_selection(conn, 'login', login, selection, expected_revision=0)
        revision = credential_scope.get(conn, 'login', login)['revision']
    db.close()
    assert browser_login_fill._saved_value('child', login) is not None
    entered, release, attempted = Event(), Event(), Event()
    reads = []
    original = saved_logins.password_for_fill

    def counted(*args, **kwargs):
        reads.append(True)
        return original(*args, **kwargs)

    monkeypatch.setattr(saved_logins, 'password_for_fill', counted)

    def narrow():
        with write_transaction(None, scope='test_scope_narrow') as conn:
            credential_scope.set_selection(conn, 'login', login, {**selection, 'agents': []}, expected_revision=revision)
            entered.set()
            assert release.wait(20)

    def read():
        attempted.set()
        return browser_login_fill._saved_value('child', login)

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(narrow)
        assert entered.wait(20)
        second = pool.submit(read)
        assert attempted.wait(20)
        release.set()
        first.result(timeout=30)
        assert second.result(timeout=30) is None
    assert reads == []


def test_narrowing_during_resolve_completes_and_refuses_read(isolated_db, tmp_path, monkeypatch):
    from uuid import uuid4

    monkeypatch.setattr('infra.config.STATE_ROOT', tmp_path / 'private')
    monkeypatch.setattr(saved_login_fills, '_approvals', {})
    db = get_db()
    db.execute('INSERT INTO threads (id,user_id,title,created_at,updated_at) VALUES (?,?,?,?,?)',
               ('agent', 'person', 'Agent', 't', 't'))
    db.execute('INSERT INTO threads (id,user_id,title,spawned_by,created_at,updated_at) VALUES (?,?,?,?,?,?)',
               ('child', 'person', 'Worker', 'agent', 't', 't'))
    db.commit()
    login = saved_logins.save_login(site='https://example.com', username='example',
                                    password=uuid4().hex, saved_by='person', db=db)
    selection = {'everyone': False, 'projects': [], 'outside': False, 'agents': ['agent']}
    with write_transaction(db, scope='test_child_scope') as conn:
        credential_scope.set_selection(conn, 'login', login, selection, expected_revision=0)
        revision = credential_scope.get(conn, 'login', login)['revision']
    db.close()
    entered, release, attempted, narrowed = Event(), Event(), Event(), Event()
    original = saved_logins.password_for_fill

    def paused(*args, **kwargs):
        entered.set()
        assert release.wait(20)
        return original(*args, **kwargs)

    monkeypatch.setattr(saved_logins, 'password_for_fill', paused)

    def narrow():
        attempted.set()
        with write_transaction(None, scope='test_child_narrow') as conn:
            credential_scope.set_selection(conn, 'login', login, {**selection, 'agents': []},
                                           expected_revision=revision)
        narrowed.set()

    with ThreadPoolExecutor(max_workers=2) as pool:
        read = pool.submit(browser_login_fill._saved_value, 'child', login)
        assert entered.wait(20)
        mutation = pool.submit(narrow)
        try:
            assert attempted.wait(20)
            assert narrowed.wait(20)
        finally:
            release.set()
        assert read.result(timeout=30) is None
        mutation.result(timeout=30)
    assert browser_login_fill._saved_value('child', login) is None


def test_login_checks_are_serialized_and_private_read_is_outside_transaction(isolated_db, tmp_path, monkeypatch):
    monkeypatch.setattr('infra.config.STATE_ROOT', tmp_path / 'private')
    monkeypatch.setattr(saved_login_fills, '_approvals', {})
    db = get_db()
    db.execute('INSERT INTO threads (id,user_id,title,created_at,updated_at) VALUES (?,?,?,?,?)',
               ('agent', 'person', 'Agent', 't', 't'))
    db.commit()
    login = saved_logins.save_login(site='https://example.com', username='example',
                                    password='test-value-only', saved_by='person', db=db)
    with write_transaction(db, scope='test_scope_initial') as conn:
        credential_scope.set_selection(conn, 'login', login,
            {'everyone': False, 'projects': [], 'outside': False, 'agents': ['agent']}, expected_revision=0)
    observed = []
    from infra import key_store_values, saved_login_scope
    original = key_store_values.resolve
    original_check = saved_login_scope.may_fill
    checks = []

    def checked(conn, *args, **kwargs):
        observed.append(conn.in_transaction)
        return original(conn, *args, **kwargs)

    def checked_auth(*args, **kwargs):
        checks.append(kwargs['db'].in_transaction)
        return original_check(*args, **kwargs)

    monkeypatch.setattr(key_store_values, 'resolve', checked)
    monkeypatch.setattr(saved_login_scope, 'may_fill', checked_auth)
    assert browser_login_fill._saved_value('agent', login) is not None
    assert observed and not any(observed)
    assert checks == [True, True]
    db.close()


def test_item_checks_site_serialized_and_reads_outside_transaction(isolated_db, tmp_path, monkeypatch):
    from host_access import browser_item_fill
    from infra import key_store, saved_items

    monkeypatch.setattr('infra.config.STATE_ROOT', tmp_path / 'private')
    monkeypatch.setattr(saved_login_fills, '_approvals', {})
    db = get_db()
    db.execute('INSERT INTO threads (id,user_id,title,created_at,updated_at) VALUES (?,?,?,?,?)',
               ('agent', 'person', 'Agent', 't', 't'))
    db.commit()
    key_store.add_entry('membership', 'Membership', '', added_by_thread_id=None, added_by_name=None)
    key_store.set_value('membership', 'test-value-only')
    with write_transaction(db, scope='test_item_scope') as conn:
        credential_scope.add_standing(conn, 'item', 'membership', 'agent', 'https://example.com',
                                      expected_revision=0)
    observed = []
    from infra import key_store_values, saved_item_fills
    original = key_store_values.resolve
    original_check = saved_item_fills.granted_site
    checks = []

    def checked(conn, *args, **kwargs):
        observed.append(conn.in_transaction)
        return original(conn, *args, **kwargs)

    def checked_auth(*args, **kwargs):
        checks.append(kwargs['db'].in_transaction)
        return original_check(*args, **kwargs)

    monkeypatch.setattr(key_store_values, 'resolve', checked)
    monkeypatch.setattr(saved_item_fills, 'granted_site', checked_auth)
    assert browser_item_fill._saved_value('agent', 'membership', 'https://other.example') is None
    assert browser_item_fill._saved_value('agent', 'membership', 'https://example.com') is not None
    assert observed and not any(observed)
    assert checks == [True, True, True]
    db.close()


@pytest.mark.parametrize('change', ['generation', 'delete', 'recreate'])
def test_change_during_value_resolution_is_refused(isolated_db, tmp_path, monkeypatch, change):
    from infra import credential_generations

    monkeypatch.setattr('infra.config.STATE_ROOT', tmp_path / 'private')
    monkeypatch.setattr(saved_login_fills, '_approvals', {})
    db = get_db()
    db.execute('INSERT INTO threads (id,user_id,title,created_at,updated_at) VALUES (?,?,?,?,?)',
               ('agent', 'person', 'Agent', 't', 't'))
    db.commit()
    login = saved_logins.save_login(site='https://example.com', username='example',
                                    password='[REDACTED]', saved_by='person', db=db)  # gitleaks:allow
    with write_transaction(db, scope='test_initial_scope') as conn:
        credential_scope.set_selection(conn, 'login', login,
            {'everyone': True, 'projects': [], 'outside': False, 'agents': []}, expected_revision=0)
    db.close()
    original = saved_logins.password_for_fill

    def resolve(*args, **kwargs):
        value = original(*args, **kwargs)
        with write_transaction(None, scope='test_intervening_change') as conn:
            if change == 'generation':
                credential_generations.advance(conn, 'login', login)
            else:
                credential_generations.mark_thread_deleted(conn, 'agent')
                conn.execute('DELETE FROM threads WHERE id=?', ('agent',))
                if change == 'recreate':
                    conn.execute('INSERT INTO threads (id,user_id,title,created_at,updated_at) VALUES (?,?,?,?,?)',
                                 ('agent', 'person', 'Agent', 't', 't'))
        return value

    monkeypatch.setattr(saved_logins, 'password_for_fill', resolve)
    assert browser_login_fill._saved_value('agent', login) is None
