"""How a save body is read: a thread id and an optional access selection, whatever its size.

``saved_logins._save_body`` parses the body the way the Settings scope route parses its own
(``api/credential_scope.py:148-157``): no size cap of the route's own, only the shape checked. An id that is not
the person's is refused by ``validate_selection``, which is the real check; the route that calls this one reads no
table on the way in.
"""

import json

import pytest
from fastapi import HTTPException

from api import saved_logins

_THREAD_ID = 'a' * 36


def _request(payload: bytes):
    """A request that hands ``payload`` to ``request.json()`` the way the real one hands its body."""

    class Request:
        async def json(self) -> object:
            text = payload.decode()
            return json.loads(text)

    return Request()


@pytest.mark.asyncio
async def test_a_selection_of_1500_ids_is_answered_without_a_database_read(monkeypatch):
    def forbidden(*_args, **_kwargs):
        raise AssertionError('reading a save body reads no table')

    monkeypatch.setattr(saved_logins, 'run_in_db', forbidden)
    selection = {'everyone': False, 'projects': [], 'outside': False, 'agents': [f'{n:036x}' for n in range(1500)]}
    payload = json.dumps({'thread_id': _THREAD_ID, 'selection': selection}).encode()
    assert len(payload) > 60_000

    assert await saved_logins._save_body(_request(payload)) == {'thread_id': _THREAD_ID, 'selection': selection}


@pytest.mark.asyncio
@pytest.mark.parametrize('payload', [
    b'',
    b'not json',
    b'{"thread_id": "',
    b'[]',
    b'"a thread id"',
    b'{}',
    b'{"thread_id": ""}',
    b'{"thread_id": 3}',
    b'{"thread_id": "t", "selection": []}',
    b'{"thread_id": "t", "selection": "everyone"}',
    b'{"selection": {}}',
    b'\xff',
])
async def test_a_body_that_is_not_a_thread_id_with_an_optional_selection_is_refused(payload):
    """Only these shapes are answered: a named thread, and a selection that is an object when it is there."""
    with pytest.raises(HTTPException) as refused:
        await saved_logins._save_body(_request(payload))
    assert refused.value.status_code == 400
    assert refused.value.detail == saved_logins._BAD_BODY
