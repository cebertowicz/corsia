"""How a save body is read: a thread id, offer id and optional access selection, whatever its size.

``saved_logins._save_body`` parses the body the way ``put_scope`` in ``api/credential_scope.py`` parses its own:
no size cap of the route's own, only the shape checked. An id that is not the person's is refused by
``validate_selection``, which is the real check; the route that calls this one reads no table on the way in.
"""

import json

import pytest
from fastapi import HTTPException

from api import saved_logins

_THREAD_ID = 'a' * 36
_OFFER_ID = 'b' * 32


def _request(payload: bytes):
    """A request that hands ``payload`` to ``request.json()`` the way the real one hands its body."""

    class Request:
        async def json(self) -> object:
            text = payload.decode()
            return json.loads(text)

    return Request()


@pytest.mark.asyncio
async def test_offer_id_and_selection_of_1500_ids_are_answered_without_a_database_read(monkeypatch):
    def forbidden(*_args, **_kwargs):
        raise AssertionError('reading a save body reads no table')

    monkeypatch.setattr(saved_logins, 'run_in_db', forbidden)
    selection = {'everyone': False, 'projects': [], 'outside': False, 'agents': [f'{n:036x}' for n in range(1500)]}
    payload = json.dumps({'thread_id': _THREAD_ID, 'offer_id': _OFFER_ID, 'selection': selection}).encode()
    assert len(payload) > 60_000

    assert await saved_logins._save_body(_request(payload)) == {'thread_id': _THREAD_ID, 'offer_id': _OFFER_ID, 'selection': selection}


@pytest.mark.asyncio
@pytest.mark.parametrize('body', [{'thread_id': _THREAD_ID}, {'thread_id': _THREAD_ID, 'offer_id': ''}])
async def test_missing_or_empty_offer_id_is_refused(body):
    with pytest.raises(HTTPException) as refused:
        await saved_logins._save_body(_request(json.dumps(body).encode()))
    assert refused.value.status_code == 400
    assert refused.value.detail == saved_logins._NO_OFFER_ID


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
async def test_bad_thread_or_selection_shape_is_refused_before_offer_id_validation(payload):
    """A named thread and an object selection, when present, are checked before the offer id."""
    with pytest.raises(HTTPException) as refused:
        await saved_logins._save_body(_request(payload))
    assert refused.value.status_code == 400
    assert refused.value.detail == saved_logins._BAD_BODY
