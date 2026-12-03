"""The final authorization detects changes while a credential value is resolved."""
import pytest

from host_access import browser_login_fill
from infra import credential_scope, saved_login_fills, saved_logins
from infra.database import get_db, write_transaction


@pytest.fixture
def login_world(isolated_db, tmp_path, monkeypatch):
    monkeypatch.setattr('infra.config.STATE_ROOT', tmp_path / 'private')
    monkeypatch.setattr(saved_login_fills, '_approvals', {})
    db = get_db()
    db.execute('INSERT INTO threads (id,user_id,title,created_at,updated_at) VALUES (?,?,?,?,?)',
               ('agent', 'person', 'Agent', 't', 't'))
    db.commit()
    login = saved_logins.save_login(site='https://example.com', username='example',
                                    password='test-value-only', saved_by='person', db=db)  # gitleaks:allow
    with write_transaction(db, scope='test_initial_scope') as conn:
        credential_scope.set_selection(conn, 'login', login,
            {'everyone': True, 'projects': [], 'outside': False, 'agents': []}, expected_revision=0)
    db.close()
    return login


def test_login_narrowing_marks_only_owners_root_threads(login_world):
    db = get_db()
    db.execute('INSERT INTO threads (id,user_id,title,created_at,updated_at) VALUES (?,?,?,?,?)',
               ('other', 'other-person', 'Other', 't', 't'))
    db.commit()
    with write_transaction(db, scope='test_owner_scope') as conn:
        revision = credential_scope.get(conn, 'login', login_world)['revision']
        credential_scope.set_selection(conn, 'login', login_world,
            {'everyone': False, 'projects': [], 'outside': False, 'agents': []}, expected_revision=revision)
    markers = {row[0] for row in db.execute(
        "SELECT agent_id FROM credential_scope_removals WHERE kind='login' AND credential_id=?", (login_world,))}
    assert markers == {'agent'}
    db.close()


def test_read_without_intervening_change_succeeds(login_world):
    assert browser_login_fill._saved_value('agent', login_world) == 'test-value-only'


def test_stale_item_reference_can_be_approved_but_cannot_fill(isolated_db, tmp_path, monkeypatch):
    from host_access import browser_item_fill
    from infra import key_store, key_store_values, saved_items

    monkeypatch.setattr('infra.config.STATE_ROOT', tmp_path / 'private')
    monkeypatch.setattr(saved_login_fills, '_approvals', {})
    db = get_db()
    db.execute('INSERT INTO threads (id,user_id,title,created_at,updated_at) VALUES (?,?,?,?,?)',
               ('agent', 'person', 'Agent', 't', 't'))
    db.commit()
    key_store.add_entry('membership', 'Membership', '', added_by_thread_id=None, added_by_name=None)
    key_store.set_value('membership', 'test-value-only')  # gitleaks:allow
    assert db.execute('SELECT value_ref FROM key_store_entries WHERE name=?', ('membership',)).fetchone()[0]
    key_store_values._write({})  # Simulate a missing value while preserving the disposable DB reference.
    request = saved_login_fills.open_request(
        'agent', ('person', 'agent', 'Agent'), None, lambda item: False,
        kind=saved_login_fills.ITEM, login_id=None, item='membership', item_label='Membership',
        site='https://example.com', username='')
    approved = saved_login_fills.approve_fill(request['id'], user_id='person', revision=request['revision'],
                                              application_hash=request['application_hash'], duration_seconds=900)
    assert approved['state'] == saved_login_fills.ACTIVE
    assert browser_item_fill._saved_value('agent', 'membership', 'https://example.com') is None
    import asyncio
    from unittest.mock import AsyncMock

    fill = AsyncMock()
    monkeypatch.setattr(browser_item_fill.page, 'fill_item', fill)
    status = asyncio.run(browser_item_fill._put(None, None, 'agent', 'membership', 'https://example.com', 0))
    assert status == 'no_grant'
    assert browser_item_fill._line(status, saved_items.SavedItem('membership', 'Membership', False), 'https://example.com') == (
        'The saved item "Membership" wasn\'t filled: the person\'s approval ended before it could be used.'
    )
    fill.assert_not_awaited()
    db.close()
