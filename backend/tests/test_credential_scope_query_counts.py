"""Count SQL statements for the credential choice routes and approval reads."""
import pytest

from auth_fixtures import OWNER_SESSION_TOKEN, OWNER_USER
from test_credential_scope_api import client  # Reuse the isolated API world.


@pytest.mark.asyncio
async def test_choice_routes_and_approval_read_statement_counts(client, monkeypatch):
    from api import credential_scope as api
    from infra import saved_login_fills, saved_logins
    from infra.database import get_db
    from infra.db_async import run_in_db

    monkeypatch.setattr(saved_login_fills, '_approvals', {})
    login = await run_in_db(lambda: saved_logins.save_login(
        site='https://example.com', username='name', password='[REDACTED]', saved_by=OWNER_USER))  # gitleaks:allow
    statements = []

    def traced(fn, *args, **kwargs):
        db = get_db()
        db.set_trace_callback(statements.append)
        try:
            return fn(*args, **kwargs)
        finally:
            db.set_trace_callback(None)

    async def traced_run(fn, *args, **kwargs):
        return await run_in_db(traced, fn, *args, **kwargs)

    from infra import auth
    resolve_token = auth.resolve_token
    monkeypatch.setattr(auth, 'resolve_token', lambda token: traced(resolve_token, token))
    monkeypatch.setattr(api, 'run_in_db', traced_run)
    headers = {'Authorization': f'Bearer {OWNER_SESSION_TOKEN}'}
    path = f'/api/credential-scope/login/{login}'
    counts = {}

    async def measure(name, call):
        statements.clear()
        response = await call
        assert response.status_code == 200
        counts[name] = len(statements)
        return response.json()

    choice = await measure('get', client.get(path, headers=headers))
    await measure('choices', client.get('/api/credential-scope/choices', headers=headers))
    await measure('options', client.get(path + '/options', headers=headers))
    selection = {'everyone': False, 'projects': [], 'outside': False, 'agents': ['visible']}
    await measure('put', client.put(path, headers=headers, json={'selection': selection, 'revision': choice['revision'], 'signs_out': False}))

    statements.clear()
    request = await run_in_db(traced, saved_login_fills.open_request, 'visible', (OWNER_USER, 'visible', 'visible'),
                              None, lambda item: False, login_id=login, site='https://example.com', username='name')
    request_statements = [sql.split(None, 1)[0].upper() for sql in statements]
    for name, fn, args, kwargs in [
        ('listed', saved_login_fills.listed, (OWNER_USER,), {}),
        ('approval_get', saved_login_fills.get, (request['id'],), {'user_id': OWNER_USER}),
    ]:
        statements.clear()
        result = await run_in_db(traced, fn, *args, **kwargs)
        assert result
        counts[name] = len(statements)
    statements.clear()
    await run_in_db(traced, saved_login_fills.approve_fill, request['id'], user_id=OWNER_USER,
                    revision=request['revision'], application_hash=request['application_hash'], duration_seconds=900)
    approval_statements = [sql.split(None, 1)[0].upper() for sql in statements]
    # Counts include token lookup and transaction control for HTTP routes.
    assert counts == {'get': 4, 'choices': 9, 'options': 5, 'put': 15, 'listed': 1, 'approval_get': 1}
    assert request_statements == ['PRAGMA', 'BEGIN'] + ['SELECT'] * 9 + ['COMMIT', 'SELECT']
    # 10 for the approval, then 6 for the ask's exit record (its row, the person's zone) in its own transaction
    # once the answer stands.
    assert len(approval_statements) == 16
    assert approval_statements[9:15] == ['PRAGMA', 'BEGIN', 'SELECT', 'SELECT', 'INSERT', 'COMMIT']
    assert 'BEGIN' in approval_statements and 'COMMIT' in approval_statements
