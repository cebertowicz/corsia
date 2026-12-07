"""Oversized save bodies are stopped while they stream in."""

import pytest
from fastapi import HTTPException

from api import saved_logins


@pytest.mark.asyncio
async def test_save_body_stops_reading_after_bound(monkeypatch):
    async def limit(_fn, _user_id):
        return 1100

    monkeypatch.setattr(saved_logins, 'run_in_db', limit)
    consumed = []

    class Request:
        async def stream(self):
            for chunk in (b'x' * 1024, b'x' * 100, b'must not be read'):
                consumed.append(chunk)
                yield chunk

        async def body(self):
            return b''.join([chunk async for chunk in self.stream()])

    with pytest.raises(HTTPException) as refused:
        await saved_logins._save_body(Request(), 'person')
    assert refused.value.status_code == 400
    assert len(consumed) == 2
