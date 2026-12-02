"""The final login read and a scope change must have one transaction order."""
from concurrent.futures import ThreadPoolExecutor
from threading import Event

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


def test_child_read_that_wins_finishes_before_narrowing(isolated_db, tmp_path, monkeypatch):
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
            assert not narrowed.wait(0.2)
        finally:
            release.set()
        assert read.result(timeout=30) is not None
        mutation.result(timeout=30)
    assert browser_login_fill._saved_value('child', login) is None


def test_policy_and_private_read_share_the_write_transaction(isolated_db, tmp_path, monkeypatch):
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
    original = saved_logins.password_for_fill

    def checked(*args, **kwargs):
        conn = kwargs['db']
        observed.append(conn.in_transaction)
        return original(*args, **kwargs)

    monkeypatch.setattr(saved_logins, 'password_for_fill', checked)
    assert browser_login_fill._saved_value('agent', login) is not None
    assert observed == [True]
    db.close()


def test_item_final_read_checks_site_and_runs_in_write_transaction(isolated_db, tmp_path, monkeypatch):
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
    original = saved_items.item_value_for_fill

    def checked(*args, **kwargs):
        observed.append(kwargs['db'].in_transaction)
        return original(*args, **kwargs)

    monkeypatch.setattr(saved_items, 'item_value_for_fill', checked)
    assert browser_item_fill._saved_value('agent', 'membership', 'https://other.example') is None
    assert browser_item_fill._saved_value('agent', 'membership', 'https://example.com') is not None
    assert observed == [True]
    db.close()
