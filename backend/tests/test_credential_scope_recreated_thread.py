"""A new chat must not inherit an old chat's credential grants."""
from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest

from infra import saved_login_scope as fill_scope


@pytest.mark.parametrize('approve_old', [False, True])
def test_recreated_thread_does_not_inherit_timed_or_standing_access(isolated_db, tmp_path, monkeypatch, approve_old):
    from core.thread_family import delete_thread_family
    from infra import credential_scope, fresh_threads, saved_login_fills as fills, saved_logins
    from infra.database import get_db, write_transaction

    monkeypatch.setattr('infra.config.STATE_ROOT', tmp_path / 'private')
    monkeypatch.setattr(fills, '_approvals', {})
    fresh_threads.create_fresh_thread(user_id='person', thread_id='same-id', title='Old')
    login = saved_logins.save_login(site='https://example.com', username='name',
                                    password='test-password-only', saved_by='person')
    db = get_db()
    selection = {'everyone': False, 'projects': [], 'outside': False, 'agents': ['same-id']}
    with write_transaction(db, scope='test_select_thread') as conn:
        credential_scope.set_selection(conn, 'login', login, selection, expected_revision=0)
    request = fills.request_fill('same-id', login)
    if approve_old:
        fills.approve_fill(request['id'], user_id='person', revision=request['revision'],
                           application_hash=request['application_hash'], duration_seconds=60)
    entered, release = Event(), Event()
    original_remove = fills._remove

    def pause_cleanup(predicate, cause):
        entered.set()
        assert release.wait(5)
        return original_remove(predicate, cause)

    monkeypatch.setattr(fills, '_remove', pause_cleanup)

    def delete():
        with write_transaction(None, scope='test_delete_thread') as conn:
            delete_thread_family(conn, ['same-id'])

    with ThreadPoolExecutor(max_workers=1) as pool:
        deletion = pool.submit(delete)
        try:
            assert entered.wait(5)
            fresh_threads.create_fresh_thread(user_id='person', thread_id='same-id', title='New')
            assert credential_scope.check(db, 'login', login, 'same-id').status == 'outside'
            assert not fill_scope.may_fill('same-id', login)
            with pytest.raises(fills.FillApprovalNotFound):
                fills.get(request['id'], user_id='person')
            fresh = fills.request_fill('same-id', login)
            fills.approve_fill(fresh['id'], user_id='person', revision=fresh['revision'],
                               application_hash=fresh['application_hash'], duration_seconds=60)
            assert fill_scope.may_fill('same-id', login)
        finally:
            release.set()
            deletion.result(timeout=5)
    assert fill_scope.may_fill('same-id', login)
    db.close()
