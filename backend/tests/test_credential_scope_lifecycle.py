"""Credential choices follow the lifecycle of visible agents."""
import pytest


@pytest.mark.asyncio
async def test_deleting_visible_agent_removes_choice_and_sites(isolated_db, monkeypatch):
    import asyncio
    from api import thread_mutations
    from infra import credential_scope
    from infra.database import get_db, write_transaction

    def seed():
        db = get_db()
        db.execute("INSERT INTO threads (id,user_id,title,agent_enabled,created_at,updated_at) VALUES (?,?,?,?,?,?)",
                   ('agent', 'user', 'Agent', 1, 't', 't'))
        db.commit()
        with write_transaction(db, scope='test_scope_lifecycle') as conn:
            credential_scope.set_selection(conn, 'item', 'membership',
                                           {'everyone': False, 'projects': [], 'outside': False, 'agents': ['agent']},
                                           expected_revision=0)
            credential_scope.add_site(conn, 'membership', 'agent', 'https://example.com')
        db.close()

    await asyncio.to_thread(seed)

    async def quiesce(thread_id, *, user_id):
        return {}

    async def _auth_stub(token):
        return {'id': 'user'}
    monkeypatch.setattr(thread_mutations, "authenticate_async", _auth_stub)
    monkeypatch.setattr(thread_mutations.runtime_boundary, 'quiesce_thread_runtimes', quiesce)
    await thread_mutations.delete_thread('agent', 'token')
    db = get_db()
    assert credential_scope.get(db, 'item', 'membership')['selection']['agents'] == []
    assert db.execute('SELECT 1 FROM credential_item_sites WHERE agent_id=?', ('agent',)).fetchone() is None
    db.close()
