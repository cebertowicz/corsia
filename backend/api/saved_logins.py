"""The person's own saved-login routes: the save offer, and the list of saved logins.

Every route needs the signed-in person's session (``require_human_user``); an
agent's token is refused. A route that changes something (Save, Not now,
Delete) takes that session from the ``Authorization`` header only, as the key
store's own writes do: a session in the URL reaches logs, referrers and
browser history, so it authorizes the reads here and no change. The offer routes also need a thread the person owns,
and resolve its current browser session on the server, so an offer from an
earlier browser session never shows. No route carries a password. Not now reads
only ``thread_id`` from its body; Save reads ``thread_id``, the shown offer's
``offer_id`` and its optional access selection. Refusals never echo the request.
"""

from __future__ import annotations

import json
import logging
from dataclasses import asdict

from fastapi import APIRouter, Depends, HTTPException, Request

from api.key_write_guard import verified_write
from api.keys import _body, _human_session
import infra.saved_login_never_sites as saved_login_never_sites  # mypy resolves a new submodule only this way
from infra import saved_login_offers, saved_logins
from infra.auth import require_human_user, require_user_header_only
from infra.database import get_db, write_transaction
from infra.db_async import run_in_db
from infra.key_store_values import KeyStoreError
from infra.queries import get_thread_for_user

log = logging.getLogger(__name__)
router = APIRouter(prefix="/api/saved-logins", tags=["saved-logins"])

_NO_THREAD = "Couldn’t find this chat. Sign in again in another chat to save the login."
_BAD_BODY = "Couldn’t do that: the request didn’t name a valid chat. Send it again with the chat’s id."
#: Save's refusal when the chat is named and the offer is not.
_NO_OFFER_ID = "Couldn’t save the login: the request didn’t name the offer. Read the chat’s offer again, then send its offer_id."
#: The person's words for a delete with nothing to delete; the saved-logins module keeps its neutral text.
_NO_LOGIN_TO_DELETE = "There’s no saved login to delete."
#: Save's answer to any other key store refusal. The offer is kept, so Save can be pressed again;
#: the refusal's own fixed text goes to the log with the thread id, never to the person.
_SAVE_FAILED = "Couldn’t save the login. Try again."
_BAD_SELECTION = "Couldn’t use that choice. Choose who can use it and try again."
_NEVER_FAILED = "Couldn’t update this site. Try again."
#: The offer's own Never failed, so the dock stays and the choice can be made again. Undoing a Never choice in Settings is the sentence above.
_NEVER_CHOICE_FAILED = "Couldn’t save that choice. Try again."
#: Limit small request bodies; Save permits the same selection size as Settings.
MAX_BODY_BYTES = 1024


def require_person_write(user: dict = Depends(require_user_header_only)) -> dict:
    """The signed-in person's session for a change, read from the ``Authorization`` header only."""
    return require_human_user(user)


async def _body_object(request: Request) -> dict:
    """The request's small JSON object; any other shape is a fixed refusal."""
    raw = await request.body()
    try:
        if len(raw) > MAX_BODY_BYTES:
            raise ValueError
        body = json.loads(raw)
        if not isinstance(body, dict):
            raise ValueError
    except ValueError:
        raise HTTPException(400, _BAD_BODY) from None
    return body


async def _thread_id(request: Request) -> str:
    """The ``thread_id`` from a small JSON body; any other shape is a fixed refusal."""
    body = await _body_object(request)
    if set(body) != {'thread_id'}:
        raise HTTPException(400, _BAD_BODY)
    thread_id = body.get("thread_id")
    if not isinstance(thread_id, str) or not thread_id:
        raise HTTPException(400, _BAD_BODY)
    return thread_id


async def _save_body(request: Request) -> dict:
    """Read a save body with a thread id, offer id and optional access selection.

    Read the way Settings' own scope change is read (`put_scope` in `api/credential_scope.py`): the body is parsed
    as it is, with no size cap of this route's own, so any selection Settings accepts here is accepted here too.
    Only the shape is checked below; `validate_selection` is the real check and refuses any id that is not this
    person's. This route answers a person's own session and reading its body touches no table.
    """
    try:
        body = await request.json()
        if not isinstance(body, dict) or not isinstance(body.get('thread_id'), str) or not body['thread_id']:
            raise ValueError('Invalid credential scope')
        if 'selection' in body and not isinstance(body['selection'], dict):
            raise ValueError('Invalid credential scope')
    except (ValueError, UnicodeDecodeError):
        raise HTTPException(400, _BAD_BODY) from None
    if not isinstance(body.get('offer_id'), str) or not body['offer_id']:
        raise HTTPException(400, _NO_OFFER_ID)
    return body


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
    view = await run_in_db(saved_login_offers.pending_offer, await _session_key(thread_id, user), person_id=user['id'])
    return {"offer": asdict(view) if view is not None else None}


def _offer_options(thread_id: str, key: str | None, user_id: str) -> dict:
    from api.credential_scope import catalog
    from core.thread_identity import root_visible_thread_id
    from infra.queries import thread_available_sql
    from infra.thread_title_constants import DEFAULT_THREAD_TITLE

    if saved_login_offers.pending_offer(key, person_id=user_id) is None:
        raise HTTPException(409, saved_login_offers.NO_OFFER)
    db = get_db()
    root = root_visible_thread_id(thread_id, db=db)
    row = db.execute(
        'SELECT t.id,t.title,t.project_id,p.status AS project_status, '
        f'{thread_available_sql("t")} AS active FROM threads t '
        'LEFT JOIN projects p ON p.id=t.project_id WHERE t.id=? AND t.user_id=?', (root, user_id),
    ).fetchone() if root else None
    selection = {'everyone': False, 'projects': [], 'outside': False, 'agents': []}
    agent = None
    if row is not None:
        active = bool(row['active'] and (row['project_id'] is None or row['project_status'] == 'active'))
        if active:
            if row['project_id'] is None:
                selection['outside'] = True
            else:
                selection['projects'] = [row['project_id']]
        agent = {'id': row['id'], 'title': (row['title'] or '').strip() or DEFAULT_THREAD_TITLE,
                 'project_id': row['project_id'], 'active': active}
    return {'agent': agent, 'selection': selection, 'options': catalog(db, user_id, selection)}


@router.get('/offer/options')
async def offer_options(thread_id: str, user: dict = Depends(require_human_user)) -> dict:
    key = await _session_key(thread_id, user)
    return await run_in_db(_offer_options, thread_id, key, user['id'])


@router.post("/offer/save")
async def save_offer(request: Request, user: dict = Depends(require_person_write)) -> dict:
    """Save the offer the person was shown, then drop it.

    409 with ``NO_OFFER`` when no confirmed offer is held, which includes a closed or relaunched
    browser, or when the held offer is not the ``offer_id`` the body names: a newer sign-in that
    replaced it leaves that offer untouched. 500 with fixed text for any other key store refusal,
    the offer kept and the refusal's fixed text logged; 400 for a bad body; 404 when the person
    has no such chat.
    """
    body = await _save_body(request)
    thread_id = body['thread_id']
    key = await _session_key(thread_id, user)
    try:
        if set(body) - {'thread_id', 'offer_id', 'selection'}:
            raise ValueError('Invalid credential scope')

        def save() -> dict:
            from infra import credential_scope

            arguments = {'selection': body['selection']} if 'selection' in body else {}
            login_id = saved_login_offers.save_offer(key, body['offer_id'], saved_by=user['id'], **arguments)
            choice = credential_scope.get(get_db(), 'login', login_id)
            return {'saved': True, 'place': choice['selection'] if choice else None}

        return await run_in_db(save)
    except KeyStoreError as refused:
        if str(refused) == saved_login_offers.NO_OFFER:
            raise HTTPException(409, str(refused)) from None
        log.error("Saving a login for thread %s failed: %s", thread_id, refused)
        raise HTTPException(500, _SAVE_FAILED) from None
    except ValueError:
        raise HTTPException(400, _BAD_SELECTION) from None


@router.post('/offer/never')
async def never_offer(request: Request, user: dict = Depends(require_person_write)) -> dict:
    body = await _body(request)
    if set(body) != {'thread_id', 'site'} or not isinstance(body.get('thread_id'), str) or not body['thread_id']:
        raise HTTPException(400, _BAD_BODY)
    thread_id = body['thread_id']
    key = await _session_key(thread_id, user)
    try:
        site = saved_logins.normalized_site(body['site'])
    except KeyStoreError:
        raise HTTPException(400, _NEVER_CHOICE_FAILED) from None
    try:
        await run_in_db(saved_login_offers.never_offer, key, site, person_id=user['id'])
    except KeyStoreError as refused:
        if str(refused) == saved_login_offers.NO_OFFER:
            raise HTTPException(409, saved_login_offers.NO_OFFER) from None
        raise HTTPException(500, _NEVER_CHOICE_FAILED) from None
    except Exception as exc:
        # The pending offer carries the password, so neither this exception's message nor its
        # traceback may reach the log: only the thread id and the exception's type name.
        log.error('Saving a Never choice for thread %s failed: %s', thread_id, type(exc).__name__)
        raise HTTPException(500, _NEVER_CHOICE_FAILED) from None
    return {'offer': None}


@router.get('/never-sites')
async def list_never_sites(user: dict = Depends(require_human_user)) -> dict:
    def read() -> list[str]:
        return saved_login_never_sites.list_sites(get_db(), user['id'])

    return {'sites': await run_in_db(read)}


@router.delete('/never-sites')
async def remove_never_site(request: Request, user: dict = Depends(require_person_write)) -> dict:
    body = await _body(request)
    if set(body) != {'site'}:
        raise HTTPException(400, _NEVER_FAILED)

    def remove() -> None:
        with write_transaction(None, scope='saved_login_never_remove') as conn:
            saved_login_never_sites.remove(conn, user['id'], body['site'])

    try:
        await run_in_db(remove)
    except KeyStoreError:
        raise HTTPException(400, _NEVER_FAILED) from None
    return {'removed': True}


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

    Needs the account password in the body, checked as Settings › Credentials checks it
    (``api.key_write_guard``): an agent driving a browser that holds the person's
    session cannot remove a login with the session alone.
    """
    user, token = session
    body = await _body(request)
    try:
        await verified_write(token, user["id"], body.get("password"), lambda: saved_logins.delete_login(login_id))
    except KeyStoreError:
        raise HTTPException(404, _NO_LOGIN_TO_DELETE) from None
    return {"deleted": login_id}
