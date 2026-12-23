"""``authenticate_async``: the token lookup off the loop, same answers as ``authenticate``.

The responsiveness test uses events only — no millisecond budgets. Its timeouts
are hang guards: if the design regresses, the test fails instead of hanging.
"""

from __future__ import annotations

import asyncio
import threading
from types import SimpleNamespace

import pytest
from auth_fixtures import OWNER_TOKEN
from fastapi import HTTPException

import infra.auth as auth
from infra.auth import authenticate_async
from infra.internal_principal import internal_request


@pytest.mark.asyncio
async def test_a_blocked_token_lookup_does_not_hold_up_the_loop(isolated_db, monkeypatch):
    """A real route's sign-in read blocks a DB worker while the loop keeps serving.

    The route's token lookup is held on a ``threading.Event``. On the fixed
    code the lookup runs on a worker, so the companion coroutine below runs
    and releases it. On the old in-loop call the whole loop is the blocked
    caller: nothing else can run, the guard times out, and the release
    assertion fails.
    """
    from api import threads as route

    started = threading.Event()
    gate = threading.Event()
    released_by_companion: list[bool] = []
    real_lookup = auth.resolve_token

    def blocked_lookup(token, db=None):
        started.set()
        released_by_companion.append(gate.wait(timeout=10))  # hang guard only
        return real_lookup(token, db)

    monkeypatch.setattr(auth, "resolve_token", blocked_lookup)

    companion_ran = asyncio.Event()

    async def companion():
        companion_ran.set()
        gate.set()

    request = asyncio.create_task(route.list_threads(OWNER_TOKEN))
    # Let the request reach its lookup before the companion exists, so the
    # lookup is genuinely blocked when the companion is created. A request that
    # ends before its lookup leaves the loop too, and raises its own error below.
    async with asyncio.timeout(10):  # hang guard only
        while not (started.is_set() or request.done()):
            await asyncio.sleep(0.01)
    release = asyncio.create_task(companion())
    result = await asyncio.wait_for(request, timeout=10)
    await release

    assert companion_ran.is_set()
    assert released_by_companion == [True]  # the companion, not the guard, released it
    assert result["threads"] == []  # the request still got its answer


def _clear_an_ask(signed_in):
    from api import attention

    return attention.post_clear("review.md", SimpleNamespace(token=signed_in))


def _open_the_browser(signed_in):
    from api import browser

    return browser.open_url("thread-1", "https://example.com", authorization=signed_in)


def _restart_this_instance(signed_in):
    from api import system_admin

    request = SimpleNamespace(query_params={system_admin._AUTH_QUERY_KEY: signed_in})
    return system_admin.system_restart_self(request, background=None)


@pytest.mark.asyncio
@pytest.mark.parametrize("call", [_clear_an_ask, _open_the_browser, _restart_this_instance])
async def test_a_route_that_signs_in_through_a_helper_reads_off_the_loop(monkeypatch, call):
    """These routes reach the lookup through a helper of their own module."""
    threads: list[int] = []

    def unknown(_credential, db=None):
        threads.append(threading.get_ident())

    monkeypatch.setattr(auth, "resolve_token", unknown)
    with pytest.raises(HTTPException) as refused:
        await call("no-such-session")
    assert refused.value.status_code == 401
    assert len(threads) == 1 and threads[0] != threading.get_ident()


@pytest.mark.asyncio
async def test_authenticate_async_returns_the_internal_user_without_a_lookup(monkeypatch):
    def explode(token, db=None):
        raise AssertionError("the internal identity must not reach the token lookup")

    monkeypatch.setattr(auth, "resolve_token", explode)
    with internal_request("u-internal", "t-1"):
        user = await authenticate_async("any-token")
    assert user == {"id": "u-internal", "thread_id": "t-1", "token_kind": "internal"}


@pytest.mark.asyncio
async def test_unknown_expired_and_empty_tokens_each_return_none(isolated_db):
    from infra.accounts import token_digest
    from infra.database import get_db

    db = get_db()
    db.execute(
        "INSERT INTO auth_tokens (token_hash, user_id, kind, created_at, expires_at)"
        " VALUES (?, ?, 'api', 't', '2020-01-01T00:00:00Z')",
        (token_digest("expired-token"), "steve"),
    )
    db.commit()
    db.close()

    assert await authenticate_async("no-such-token") is None
    assert await authenticate_async("expired-token") is None
    assert await authenticate_async("") is None
    assert await authenticate_async(None) is None