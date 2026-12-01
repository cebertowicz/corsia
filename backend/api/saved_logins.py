"""The person's own saved-login routes: the save offer, and the list of saved logins.

Every route needs the signed-in person's session (``require_human_user``); an
agent's token is refused. A route that changes something (Save, Not now,
Delete) takes that session from the ``Authorization`` header only, as the key
store's own writes do: a session in the URL reaches logs, referrers and
browser history, so it authorizes the reads here and no change. The offer routes also need a thread the person owns,
and resolve its current browser session on the server, so an offer from an
earlier browser session never shows. No route carries a password. Save and Not
now read only ``thread_id`` from their body and refuse anything else with fixed
text, so no refusal echoes what was sent.
"""

from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import asdict

from fastapi import APIRouter, Depends, HTTPException, Request

from api.key_write_guard import NOT_SAVED, PASSWORD_MAX, refusal, verified_write
from api.keys import _human_session
from infra import saved_login_fills, saved_login_offers, saved_logins
from infra.auth import require_human_user, require_user_header_only
from infra.db_async import run_in_db
from infra.key_store_values import KeyStoreError
from infra.queries import get_thread_for_user

log = logging.getLogger(__name__)
router = APIRouter(prefix="/api/saved-logins", tags=["saved-logins"])

_NO_THREAD = "Couldn’t find this chat. Sign in again in another chat to save the login."
_BAD_BODY = "Couldn’t do that: the request didn’t name a valid chat. Send it again with the chat’s id."
#: The person's words for a delete with nothing to delete; the saved-logins module keeps its neutral text.
_NO_LOGIN_TO_DELETE = "There’s no saved login to delete."
#: Save's answer to any other key store refusal. The offer is kept, so Save can be pressed again;
#: the refusal's own fixed text goes to the log with the thread id, never to the person.
_SAVE_FAILED = "Couldn’t save the login. Try again."
#: Largest body read: a JSON object holding one thread id, which is a 36-character UUID, with ample room.
MAX_BODY_BYTES = 1024
#: Largest Delete body read: a JSON object holding the account password, which may be ``PASSWORD_MAX`` characters.
MAX_DELETE_BODY_BYTES = PASSWORD_MAX * 4 + 64


def require_person_write(user: dict = Depends(require_user_header_only)) -> dict:
    """The signed-in person's session for a change, read from the ``Authorization`` header only."""
    return require_human_user(user)


async def _thread_id(request: Request) -> str:
    """The ``thread_id`` from a small JSON body; any other shape is a fixed refusal."""
    raw = await request.body()
    try:
        if len(raw) > MAX_BODY_BYTES:
            raise ValueError
        thread_id = json.loads(raw).get("thread_id")
    except (ValueError, AttributeError):
        raise HTTPException(400, _BAD_BODY) from None
    if not isinstance(thread_id, str) or not thread_id:
        raise HTTPException(400, _BAD_BODY)
    return thread_id


async def _password(request: Request) -> object:
    """The ``password`` from a small JSON body; any other shape is a fixed refusal that never echoes the body."""
    raw = await request.body()
    try:
        if len(raw) > MAX_DELETE_BODY_BYTES:
            raise ValueError
        body = json.loads(raw) if raw else {}
        if not isinstance(body, dict):
            raise ValueError
    except ValueError:
        raise refusal(400, "invalid_request", NOT_SAVED) from None
    return body.get("password")


async def _session_key(thread_id: str, user: dict) -> str | None:
    """The current browser session key of a thread the person owns, or None when no browser is open."""
    if not await run_in_db(get_thread_for_user, thread_id, user["id"]):
        raise HTTPException(404, _NO_THREAD)
    return saved_login_offers.session_key_for(thread_id)


@router.get("/offer")
async def get_offer(thread_id: str, user: dict = Depends(require_human_user)) -> dict:
    """The thread's confirmed save offer (site, username, whether it updates a saved login), or null.

    Answers null, not an error, while no confirmed offer is held; safe to repeat.
    """
    view = saved_login_offers.pending_offer(await _session_key(thread_id, user))
    return {"offer": asdict(view) if view is not None else None}


@router.post("/offer/save")
async def save_offer(request: Request, user: dict = Depends(require_person_write)) -> dict:
    """Save the thread's confirmed offer as the signed-in person, then drop it.

    409 with ``NO_OFFER`` when no confirmed offer is held, which includes a
    closed or relaunched browser; 500 with fixed text for any other key store
    refusal, the offer kept and the refusal's fixed text logged; 400 for a bad
    body; 404 when the person has no such chat.
    """
    thread_id = await _thread_id(request)
    key = await _session_key(thread_id, user)
    try:
        await run_in_db(saved_login_offers.save_offer, key, saved_by=user["id"])
    except KeyStoreError as refused:
        if str(refused) == saved_login_offers.NO_OFFER:
            raise HTTPException(409, str(refused)) from None
        log.error("Saving a login for thread %s failed: %s", thread_id, refused)
        raise HTTPException(500, _SAVE_FAILED) from None
    return {"saved": True}


@router.post("/offer/not-now")
async def not_now(request: Request, user: dict = Depends(require_person_write)) -> dict:
    """Drop the thread's offer, if any. Safe to repeat."""
    saved_login_offers.drop_offer(await _session_key(await _thread_id(request), user))
    return {"offer": None}


@router.get("")
async def list_saved_logins(_user: dict = Depends(require_human_user)) -> dict:
    """Every saved login: site, username, status, who saved it and when it was last used. Never a password."""
    return {"logins": [asdict(login) for login in await run_in_db(saved_logins.list_logins)]}


@router.delete("/{login_id}")
async def delete_saved_login(
    login_id: str, request: Request, session: tuple[dict, str] = Depends(_human_session),
) -> dict:
    """Delete one saved login and its password, ending every request and grant to fill it; 404 when there is none.

    Needs the account password in the body, checked as Settings › Keys checks it
    (``api.key_write_guard``): an agent driving a browser that holds the person's
    session cannot remove a login with the session alone.
    """
    user, token = session
    password = await _password(request)
    try:
        await verified_write(token, user["id"], password, lambda: saved_logins.delete_login(login_id))
    except KeyStoreError:
        raise HTTPException(404, _NO_LOGIN_TO_DELETE) from None
    # A worker thread: ending them records product events, a blocking write.
    await asyncio.to_thread(saved_login_fills.end_for_login, login_id, deleted=True)
    return {"deleted": login_id}
