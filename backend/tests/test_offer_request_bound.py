"""Oversized save bodies are stopped while they stream in, and stopping one reads no table.

The bound is the constant ``saved_logins.MAX_SELECTION_BODY_BYTES``, not a size worked out from how many
projects and chats a person has (reviewer thread 4831630610): an oversized body was previously answered by
scanning both tables, which put a growing read on every save that carried a large selection.
"""

import json

import pytest
from fastapi import HTTPException

from api import saved_logins

_THREAD_ID = 'a' * 36


def _request(*chunks: bytes):
    consumed: list[bytes] = []

    class Request:
        async def stream(self):
            for chunk in chunks:
                consumed.append(chunk)
                yield chunk

    return Request(), consumed


@pytest.mark.asyncio
async def test_save_body_stops_reading_at_the_fixed_cap():
    """One byte past the cap refuses, and the rest of the stream is never read."""
    request, consumed = _request(
        b'x' * saved_logins.MAX_SELECTION_BODY_BYTES, b'x', b'must not be read')

    with pytest.raises(HTTPException) as refused:
        await saved_logins._save_body(request)
    assert refused.value.status_code == 400
    assert len(consumed) == 2


@pytest.mark.asyncio
async def test_a_body_past_the_plain_bound_has_to_carry_a_selection():
    """Padding is only tolerated while it is an access selection taking the room."""
    padded = ('{"thread_id":"' + _THREAD_ID + '","padding":"' + 'p' * saved_logins.MAX_BODY_BYTES + '"}').encode()
    request, _consumed = _request(padded)

    with pytest.raises(HTTPException) as refused:
        await saved_logins._save_body(request)
    assert refused.value.status_code == 400


@pytest.mark.asyncio
async def test_a_selection_inside_the_cap_is_answered_without_a_database_read(monkeypatch):
    def forbidden(*_args, **_kwargs):
        raise AssertionError('sizing a save body must not read the database')

    monkeypatch.setattr(saved_logins, 'run_in_db', forbidden)
    selection = {'everyone': False, 'projects': ['b' * 32], 'outside': False, 'agents': ['c' * 32]}
    body = json.dumps({'thread_id': _THREAD_ID, 'selection': selection}).encode()
    assert len(body) < saved_logins.MAX_SELECTION_BODY_BYTES
    request, consumed = _request(body)

    assert await saved_logins._save_body(request) == {'thread_id': _THREAD_ID, 'selection': selection}
    assert len(consumed) == 1
