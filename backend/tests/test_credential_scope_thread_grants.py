"""Deleting one thread ends only its own pending and timed fills."""
import asyncio

import pytest

from infra import saved_login_scope as fill_scope


@pytest.mark.asyncio
async def test_child_delete_ends_only_its_approvals_after_commit(isolated_db, tmp_path, monkeypatch):
    from api import thread_mutations
    from infra import key_store, saved_item_fills, saved_login_fills as fills, saved_logins
    from infra.database import get_db, write_transaction

    monkeypatch.setattr('infra.config.STATE_ROOT', tmp_path / 'private')
    monkeypatch.setattr(fills, '_approvals', {})
    events = []
    monkeypatch.setattr(fills, '_emit', lambda action, item, properties=None: events.append((action, item.thread_id)))

    def seed():
        db = get_db()
        db.execute("INSERT INTO threads (id,user_id,title,agent_enabled,created_at,updated_at) VALUES (?,?,?,?,?,?)",
                   ('parent', 'user', 'Parent', 1, 't', 't'))
        db.execute("INSERT INTO threads (id,user_id,title,spawned_by,created_at,updated_at) VALUES (?,?,?,?,?,?)",
                   ('child', 'user', 'Child', 'parent', 't', 't'))
        db.commit()
        db.close()
        login = saved_logins.save_login(site='https://example.com', username='name',
                                        password='test-password-only', saved_by='user')
        key_store.add_entry('membership', 'Membership', '', added_by_thread_id=None, added_by_name=None)
        key_store.set_value('membership', 'test-value-only')
        for thread in ('parent', 'child'):
            request = fills.request_fill(thread, login)
            fills.approve_fill(request['id'], user_id='user', revision=request['revision'],
                               application_hash=request['application_hash'], duration_seconds=60)
        saved_item_fills.request_item_fill('child', 'membership', 'https://example.com')
        return login

    login = await asyncio.to_thread(seed)
    events.clear()

    def rolled_back():
        with pytest.raises(RuntimeError, match='abort'):
            with write_transaction(None, scope='test_thread_approval_rollback') as db:
                fill_scope.stage_thread_end(db, 'child')
                raise RuntimeError('abort')
        assert len(fills.listed('user')) == 3

    await asyncio.to_thread(rolled_back)
    assert events == []

    async def quiesce(thread_id, *, user_id):
        return {}

    async def _auth_stub(token):
        return {'id': 'user'}
    monkeypatch.setattr(thread_mutations, "authenticate_async", _auth_stub)
    monkeypatch.setattr(thread_mutations.runtime_boundary, 'quiesce_thread_runtimes', quiesce)
    await thread_mutations.delete_thread('child', 'token')
    assert [(item['thread_id'], item['state']) for item in fills.listed('user')] == [('parent', fills.ACTIVE)]
    assert fill_scope.may_fill('parent', login)
    assert events.count(('fill_revoked', 'child')) == 2
    assert ('fill_revoked', 'parent') not in events
