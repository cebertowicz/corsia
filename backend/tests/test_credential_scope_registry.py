"""Browser fill resolves scope from the registry's trusted caller, never a forged argument."""
import pytest

from infra import saved_login_fills, saved_login_scope, state
from infra.database import get_db, write_transaction
from test_browser_login_fill import SITE, USER, world  # noqa: F401 - real fill, disposable browser fixture
from tools.browser_actions import BrowserFillTool
from tools.registry import ToolRegistry

_REAL_MAY_FILL = saved_login_scope.may_fill


@pytest.mark.asyncio
async def test_forged_in_scope_thread_does_not_grant_browser_fill(world, monkeypatch):
    from infra import credential_scope

    db = get_db()
    with write_transaction(db, scope='test_registry_scope') as conn:
        for thread in ('actual', 'selected'):
            conn.execute('INSERT INTO threads (id,user_id,title,created_at,updated_at) VALUES (?,?,?,?,?)',
                         (thread, 'person', thread, 't', 't'))
        credential_scope.set_selection(conn, 'login', world.login_id,
            {'everyone': False, 'projects': [], 'outside': False, 'agents': ['selected']}, expected_revision=0)
        assert credential_scope.check(conn, 'login', world.login_id, 'selected').standing
        assert credential_scope.check(conn, 'login', world.login_id, 'actual').status == 'outside'
    monkeypatch.setattr(saved_login_scope, 'may_fill', _REAL_MAY_FILL)
    registry = ToolRegistry()
    registry.register(BrowserFillTool())
    token = state._current_thread_id.set('actual')
    try:
        result = await registry.execute('browser_fill', {
            'saved_login': {'site': SITE, 'username': USER}, '_thread_id': 'selected',
        })
    finally:
        state._current_thread_id.reset(token)
    assert result == fill_asked()
    assert world.typed == []
    requests = saved_login_fills.listed('person')
    assert any(request['thread_id'] == 'actual' for request in requests)
    assert all(request['thread_id'] != 'selected' for request in requests)
    assert world.sentinel not in result


def fill_asked():
    from host_access.browser_login_fill import ASKED
    return ASKED.format(site=SITE, username=USER)
