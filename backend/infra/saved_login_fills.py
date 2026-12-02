"""The person's timed yes before an agent's saved login or saved item is filled into a page.

An agent may have a saved login (``infra.saved_logins``) typed into a page only
under a grant: the person approved this agent's thread filling this login, for
a duration they chose, at most :data:`MAX_GRANT_SECONDS`, or until they turn it
off. There is no automatic approval of any kind, and the host-access reviewer
never decides a fill.

- :func:`request_fill` raises a pending approval; server code calls it, no
  route or tool reaches it. It may carry the timed duration the agent's task
  needs, which the drawer starts on; an agent can never ask for a standing grant.
- :func:`approve_fill`, :func:`deny_fill` and :func:`revoke_fill` are the
  person's, behind ``require_human_user``. Only :func:`approve_fill` can add
  standing access to a credential's stored scope.
- :func:`listed` is the chat's lease list: waiting requests and timed grants
  only. Stored standing access is managed in Settings, not from the chat.
- :func:`may_fill` checks the stored choice or a live timed grant for exactly
  that thread and login. A grant is not a host-access lease.

A saved item (``infra.saved_items``) goes through this same store, decisions,
list, events and durations: ``infra.saved_item_fills`` raises its request and
reads its grant. Each approval's ``kind`` says which it is, ``'login'`` or
``'item'``; an item's approval has no login (``login_id`` None) and carries the
entry's name and label, and its site is the one the person approved, not one a
login was saved for. Code that acts on a site when a grant starts or ends (such
as signing the person out of a login's site) acts only on ``kind == 'login'``:
CORSIA never signed in anywhere for an item, so its grant has no such effect.

Thread identity (C3, ``infra.saved_fill_identity``): the thread id comes from the
call's server-side context, never a tool argument; inside an agent's turn any
other thread is refused.

Requests and timed grants live in process memory; standing choices and item-site
access live in credential scope storage. Nothing here reads or holds a password
or an item's value.
"""

from __future__ import annotations

import hashlib
import json
import threading
import time
import uuid
from dataclasses import dataclass, replace
from datetime import timedelta
from typing import Any

from loguru import logger

from host_access.browser_domain import url_domain
from infra import product_events, saved_logins
from infra.key_store_values import KeyStoreError
from infra.saved_fill_identity import (
    DURATION_REFUSAL as _DURATION, MAX_GRANT_SECONDS as MAX_GRANT_SECONDS, MIN_GRANT_SECONDS as MIN_GRANT_SECONDS,
    FillApprovalError as FillApprovalError, FillApprovalNotFound as FillApprovalNotFound,
    FillApprovalNotTheirs as FillApprovalNotTheirs, FillDurationError as FillDurationError,
    context_thread as _context_thread, duration as _duration, own_thread as _own_thread,
    thread_record as thread_record, usable_login as usable_login,
)
from infra.time import utc_now, utc_now_iso

AWAITING_USER = "awaiting_user"
ACTIVE = "active"
#: An approval's kind: a saved login, or a saved item (``infra.saved_items``).
LOGIN = "login"
ITEM = "item"

_NO_REQUEST = "This sign-in request is closed. Ask the agent to try again if it still needs to sign in."
_NO_GRANT = "This approval has ended."
_NOT_CURRENT = "This request has new details. Review them, then approve or reject it."


@dataclass(frozen=True)
class _Approval:
    id: str
    thread_id: str
    root_thread_id: str
    user_id: str
    agent: str
    root_agent: str
    #: The saved login's id; None for an item.
    login_id: str | None
    #: The site the value may be filled on: the login's own site, or the one the person approved for an item.
    site: str
    #: The login's username; empty for an item.
    username: str
    created_at: str
    updated_at: str
    revision: int
    state: str
    credential_generation: int
    thread_sequence: int
    duration_seconds: int | None = None
    expires_at: str | None = None
    #: Monotonic clock deadline; a wall-clock change can't stretch a grant.
    deadline: float | None = None
    #: The credential choice shown when this request was raised.
    scope_revision: int = 0
    #: The duration the agent asked for, which the person's drawer starts on; never a standing grant.
    requested_duration_seconds: int | None = None
    #: The person chose "Until I turn it off": an active grant with no deadline.
    standing: bool = False
    #: LOGIN or ITEM. Only a login's grant may act on its site when it starts or ends.
    kind: str = LOGIN
    #: An item's key store entry name and its label; None for a login.
    item: str | None = None
    item_label: str | None = None

    @property
    def application_hash(self) -> str:
        fields = [self.id, self.thread_id, self.login_id, self.site, self.username, self.created_at]
        if self.kind == ITEM:
            fields += [self.kind, self.item, self.item_label]
        return hashlib.sha256(json.dumps(fields).encode("utf-8")).hexdigest()

    def live(self, now: float) -> bool:
        if self.state == AWAITING_USER:
            return True
        return self.state == ACTIVE and (self.standing or (self.deadline is not None and now < self.deadline))


_lock = threading.RLock()
_approvals: dict[str, _Approval] = {}


def _prune(now: float) -> list[_Approval]:
    """Drop what has run out and return it. Only a grant runs out; a waiting request stays until decided."""
    expired = [item for item in _approvals.values() if not item.live(now)]
    for item in expired:
        del _approvals[item.id]
    return expired


def _emit(action: str, item: _Approval, properties: dict[str, Any] | None = None) -> None:
    """Count a fill transition (thread, minutes; never site, username or id). Called outside the lock."""
    product_events.emit_product_event("saved_login", action, thread_id=item.thread_id, properties=properties)


def _emit_expired(expired: list[_Approval]) -> None:
    """A grant is recorded as expired when the next read drops it; a restart first drops it uncounted."""
    for item in expired:
        _emit("fill_expired", item)


def _minutes(seconds: int) -> int | float:
    return seconds // 60 if seconds % 60 == 0 else round(seconds / 60, 2)


def _login_usable(login_id: str, user_id: str) -> bool:
    """Not out of date, and saved by the person whose agent holds the grant."""
    try:
        login = saved_logins.get_login(login_id)
    except KeyStoreError:
        return False
    return login.status == saved_logins.STATUS_OK and login.saved_by == user_id


def _remove(predicate) -> list[_Approval]:
    with _lock:
        ended = [item for item in _approvals.values() if predicate(item)]
        for item in ended:
            del _approvals[item.id]
    return ended


def _stage_end(db, predicate, *, deleted: bool = True) -> None:
    """End matching approvals at commit, retaining them if the write rolls back."""
    from infra import write_effects

    with _lock:
        prior = {item.id: item for item in _approvals.values() if predicate(item)}

    def finish() -> None:
        ended = _remove(lambda item: prior.get(item.id) is item)
        _ended(ended, deleted=deleted)

    write_effects.after_commit(db, finish)


def stage_credential_end(db, kind: str, credential_id: str, *, deleted: bool = True) -> None:
    """End this credential's approvals when its change commits."""
    _stage_end(db, lambda item: item.kind == kind and
               (item.login_id if kind == LOGIN else item.item) == credential_id, deleted=deleted)


def stage_thread_end(db, thread_id: str) -> None:
    """End only this deleted thread's approvals, regardless of credential kind."""
    _stage_end(db, lambda item: item.thread_id == thread_id)


def end_for_login(login_id: str, *, deleted: bool) -> None:
    """End every request and grant for the login, standing ones included: ``fill_revoked`` on a delete,
    ``fill_expired`` when it goes out of date. The paths that make a login unusable call this as they do,
    so a re-save can't revive a grant."""
    _ended(_remove(lambda item: item.kind == LOGIN and item.login_id == login_id), deleted)


def change_scope(kind: str, credential_id: str, selection: object, *, expected_revision: int,
                 validate=None) -> dict:
    """Commit a choice and end approvals of agents who lose it in one serialized operation."""
    from infra import credential_scope
    from infra.database import write_transaction

    ended: list[_Approval] = []
    locked = False
    try:
        with write_transaction(None, scope='credential_scope_change') as db:
            if validate is not None:
                validate(db)
            _lock.acquire()
            locked = True
            old = credential_scope.get(db, kind, credential_id)
            credential_scope.set_selection(db, kind, credential_id, selection, expected_revision=expected_revision)
            new = credential_scope.get(db, kind, credential_id)
            assert new is not None
            old_selection = old['selection'] if old else None
            ended = [item for item in _approvals.values()
                     if item.kind == kind and (item.login_id if kind == LOGIN else item.item) == credential_id
                     and credential_scope.loses_access(db, old_selection, new['selection'], item.thread_id)]
        # Hold the approval lock through the database commit, so a final read cannot observe
        # the new choice while still consuming a timed grant that the choice just ended.
        for item in ended:
            del _approvals[item.id]
    finally:
        if locked:
            _lock.release()
    _ended(ended, deleted=True)
    return new


def _ended(ended: list[_Approval], deleted: bool) -> None:
    for item in ended:
        _emit("fill_revoked" if deleted else "fill_expired", item)
        logger.info("saved-{} fill ended with its {}: approval {}", item.kind, item.kind, item.id)
        _notify(item)


def _public(item: _Approval) -> dict[str, Any]:
    """What the person's surface shows: never a password, never the login's secret."""
    return {
        "id": item.id,
        "kind": "fill",
        "state": item.state,
        "thread_id": item.thread_id,
        "root_thread_id": item.root_thread_id,
        "agent": item.agent,
        "root_agent": item.root_agent,
        "site": item.site,
        #: The site's registrable domain from the Public Suffix List, so a shortened site always keeps it whole.
        "domain": url_domain(item.site),
        "username": item.username,
        "fill_kind": item.kind,
        "item_label": item.item_label,
        "revision": item.revision,
        "application_hash": item.application_hash,
        "max_duration_seconds": MAX_GRANT_SECONDS,
        "requested_duration_seconds": item.requested_duration_seconds,
        "duration_seconds": item.duration_seconds,
        "standing": item.standing,
        "expires_at": item.expires_at,
        "created_at": item.created_at,
        "updated_at": item.updated_at,
    }


def _notify(item: _Approval) -> None:
    """Nudge the person's open chats to re-read their approvals; best effort."""
    try:
        from host_access.change_nudge import changed_message
        from infra.state import ws

        ws.broadcast_to_user(item.user_id, changed_message({"id": item.id, "root_thread_id": item.root_thread_id}))
    except Exception as exc:  # noqa: BLE001 - a missed nudge leaves the next read correct
        logger.warning("saved-{} fill approval {}: change nudge not sent: {}", item.kind, item.id, type(exc).__name__)


def request_fill(thread_id: str, login_id: str, *, requested_seconds: object = None) -> dict[str, Any]:
    """Ask the person to approve this thread filling this saved login; return the request.

    ``requested_seconds`` is ``None`` or whole seconds within the cap; anything else, a standing
    grant included, raises :class:`FillDurationError` (refused, not clamped, as a lease's is).
    A request waiting or grant live for the same thread and login is returned as it is.
    """
    requested = None if requested_seconds is None else _duration(requested_seconds)
    clean_thread = _own_thread(thread_id)
    login, record = usable_login(clean_thread, login_id)
    return open_request(
        clean_thread, record, requested,
        lambda item: item.kind == LOGIN and item.login_id == login.id,
        login_id=login.id, site=login.site, username=login.username,
    )


def open_request(clean_thread: str, record: tuple[str, str, str], requested: int | None, same, **fields: Any,
                 ) -> dict[str, Any]:
    """Raise a waiting request with ``fields`` (login or item) for an already-checked thread, or return the
    request waiting or grant live for this thread that ``same`` matches, as it is. For this module and
    ``infra.saved_item_fills`` only."""
    from core.thread_identity import root_visible_thread_id
    from infra import credential_generations, credential_scope, saved_items
    from infra.database import write_transaction
    from infra.thread_title_constants import DEFAULT_THREAD_TITLE

    user_id, root, agent = record
    kind = fields.get('kind', LOGIN)
    credential_id = fields.get('login_id') if kind == LOGIN else fields.get('item')
    locked = False
    try:
        with write_transaction(None, scope='saved_fill_request') as db:
            row = db.execute('SELECT user_id FROM threads WHERE id=?', (clean_thread,)).fetchone()
            if row is None or row['user_id'] != user_id or root_visible_thread_id(clean_thread, db=db) != root:
                raise FillApprovalNotFound(_NO_REQUEST)
            root_row = db.execute('SELECT title FROM threads WHERE id=? AND user_id=?', (root, user_id)).fetchone()
            if root_row is None:
                raise FillApprovalNotFound(_NO_REQUEST)
            root_agent = (root_row['title'] or '').strip() or DEFAULT_THREAD_TITLE
            try:
                if kind == LOGIN:
                    login = saved_logins.get_login(credential_id, db=db)
                    if (login.saved_by != user_id or login.status != saved_logins.STATUS_OK or
                            login.site != fields['site'] or login.username != fields['username']):
                        raise FillApprovalError(_NOT_CURRENT)
                else:
                    saved_item = saved_items.get_item(credential_id, db=db)
                    if not saved_item.is_set or saved_item.label != fields['item_label']:
                        raise FillApprovalError(_NOT_CURRENT)
            except KeyStoreError:
                raise FillApprovalNotFound(_NO_REQUEST) from None
            generation = credential_generations.ensure(db, kind, credential_id)
            scope_record = credential_scope.get(db, kind, credential_id)
            scope_revision = scope_record['revision'] if scope_record else 0
            thread_sequence = credential_generations.current(db)
            thread_removed = db.execute('SELECT revision FROM credential_thread_removals WHERE thread_id=?',
                                        (clean_thread,)).fetchone()
            _lock.acquire()
            locked = True
            removed = db.execute(
                'SELECT revision FROM credential_scope_removals WHERE kind=? AND credential_id=? AND agent_id=?',
                (kind, credential_id, root),
            ).fetchone()
            matches = [item for item in _approvals.values() if item.thread_id == clean_thread and same(item)]
            stale = [item for item in matches if item.root_thread_id != root or
                     item.credential_generation != generation or
                     (thread_removed is not None and item.thread_sequence < thread_removed['revision']) or
                     (removed is not None and item.scope_revision < removed['revision']) or
                     (item.state == AWAITING_USER and item.scope_revision != scope_revision)]
            existing = next((item for item in matches if item not in stale and item.live(time.monotonic())), None)
        now_iso = utc_now_iso()
        expired = _prune(time.monotonic())
        for old in stale:
            _approvals.pop(old.id, None)
        if existing is None:
            item = _Approval(
                id=uuid.uuid4().hex, thread_id=clean_thread, root_thread_id=root, user_id=user_id, agent=agent,
                root_agent=root_agent,
                created_at=now_iso, updated_at=now_iso, revision=1, state=AWAITING_USER,
                requested_duration_seconds=requested, scope_revision=scope_revision,
                credential_generation=generation, thread_sequence=thread_sequence, **fields,
            )
            _approvals[item.id] = item
    finally:
        if locked:
            _lock.release()
    _emit_expired(expired)
    if existing is not None:
        return _public(existing)
    _emit("fill_requested", item, None if requested is None else {"requested_minutes": _minutes(requested)})
    logger.info("saved-{} fill requested: approval {} thread {}", item.kind, item.id, clean_thread)
    _notify(item)
    return _public(item)


def may_fill(thread_id: str, login_id: str, *, db=None) -> bool:
    """Allow a current standing choice or an exact-thread timed grant for a usable login."""
    from infra import credential_scope
    from infra.database import get_db

    if not isinstance(thread_id, str) or not thread_id or not isinstance(login_id, str) or not login_id:
        return False
    running = _context_thread()
    if running is not None and running != thread_id:
        return False
    conn = db or get_db()
    result = credential_scope.check(conn, LOGIN, login_id, thread_id)
    if result.status == 'unavailable':
        return False
    row = conn.execute('SELECT user_id FROM threads WHERE id=?', (thread_id,)).fetchone()
    if row is None:
        return False
    if result.standing:
        try:
            login = saved_logins.get_login(login_id, db=conn)
        except KeyStoreError:
            return False
        if login.saved_by == row['user_id'] and login.status == saved_logins.STATUS_OK:
            return True
    grant = live_grant(thread_id, lambda item: item.kind == LOGIN and item.login_id == login_id, db=conn)
    if grant is None:
        return False
    if row['user_id'] == grant.user_id and _login_usable(login_id, grant.user_id):
        return True
    end_for_login(login_id, deleted=False)
    return False


def live_grant(thread_id: object, same, *, db) -> _Approval | None:
    """Return a live exact-thread grant only while its credential and choice remain current."""
    from infra import credential_generations

    if not isinstance(thread_id, str) or not thread_id:
        return None
    running = _context_thread()
    if running is not None and running != thread_id:
        return None
    now = time.monotonic()
    with _lock:
        grant = next((
            item for item in _approvals.values()
            if item.state == ACTIVE and item.live(now) and item.thread_id == thread_id and same(item)
        ), None)
    if grant is None:
        return None
    credential_id = grant.login_id if grant.kind == LOGIN else grant.item
    if credential_generations.get(db, grant.kind, credential_id) != grant.credential_generation:
        return None
    thread_removed = db.execute('SELECT revision FROM credential_thread_removals WHERE thread_id=?',
                                (grant.thread_id,)).fetchone()
    if thread_removed is not None and grant.thread_sequence < thread_removed['revision']:
        return None
    removed = db.execute(
        'SELECT revision FROM credential_scope_removals WHERE kind=? AND credential_id=? AND agent_id=?',
        (grant.kind, credential_id, grant.root_thread_id),
    ).fetchone()
    return grant if removed is None or grant.scope_revision >= removed['revision'] else None


def end_where(same, *, deleted: bool) -> None:
    """End every request and grant ``same`` matches, as :func:`end_for_login` does. For ``infra.saved_item_fills``."""
    _ended(_remove(same), deleted)


def _current_views(items: list[_Approval]) -> list[_Approval]:
    """Hide approvals invalidated by a credential change even if cleanup failed."""
    if not items:
        return []
    from infra.database import get_db

    values = [{'id': item.id, 'kind': item.kind,
               'credential': item.login_id if item.kind == LOGIN else item.item,
               'agent': item.root_thread_id, 'thread': item.thread_id, 'generation': item.credential_generation,
               'thread_sequence': item.thread_sequence, 'revision': item.scope_revision, 'state': item.state}
              for item in items]
    rows = get_db().execute(
        "SELECT json_extract(j.value, '$.id') AS id FROM json_each(?) j "
        "JOIN credential_generations g ON g.kind=json_extract(j.value, '$.kind') "
        "AND g.credential_id=json_extract(j.value, '$.credential') "
        "LEFT JOIN credential_scope_removals r ON r.kind=g.kind AND r.credential_id=g.credential_id "
        "AND r.agent_id=json_extract(j.value, '$.agent') "
        "LEFT JOIN credential_scopes s ON s.kind=g.kind AND s.credential_id=g.credential_id "
        "LEFT JOIN credential_thread_removals t ON t.thread_id=json_extract(j.value, '$.thread') "
        "WHERE g.generation=json_extract(j.value, '$.generation') "
        "AND (t.revision IS NULL OR t.revision <= json_extract(j.value, '$.thread_sequence')) "
        "AND (r.revision IS NULL OR r.revision <= json_extract(j.value, '$.revision')) "
        "AND (json_extract(j.value, '$.state') != ? OR "
        "COALESCE(s.revision, 0)=json_extract(j.value, '$.revision'))",
        (json.dumps(values), AWAITING_USER),
    ).fetchall()
    current = {row['id'] for row in rows}
    return [item for item in items if item.id in current]


def listed(user_id: str, root_thread_id: str | None = None) -> list[dict[str, Any]]:
    """This person's waiting requests and live timed grants, oldest first; one chat's when a root is named.

    A standing grant is left out: the chat's lock chip is for timed grants only.
    """
    with _lock:
        expired = _prune(time.monotonic())
        items = [
            item for item in _approvals.values()
            if item.user_id == user_id and not item.standing
            and (root_thread_id is None or root_thread_id in (item.root_thread_id, item.thread_id))
        ]
    _emit_expired(expired)
    items = _current_views(items)
    items.sort(key=lambda item: (item.created_at, item.id))
    return [_public(item) for item in items]


def get(approval_id: str, *, user_id: str) -> dict[str, Any]:
    """One of this person's requests or grants, or :class:`FillApprovalNotFound`."""
    with _lock:
        expired = _prune(time.monotonic())
        item = _approvals.get(approval_id)
    _emit_expired(expired)
    if item is None or item.user_id != user_id or not _current_views([item]):
        raise FillApprovalNotFound(_NO_REQUEST)
    return _public(item)


def _current(approval_id: str, user_id: str, state: str, revision: int, application_hash: str) -> _Approval:
    item = _approvals.get(approval_id)
    if item is None or item.user_id != user_id or item.state != state or not item.live(time.monotonic()):
        raise FillApprovalNotFound(_NO_REQUEST if state == AWAITING_USER else _NO_GRANT)
    if item.revision != revision or item.application_hash != application_hash:
        raise FillApprovalError(_NOT_CURRENT)
    return item


def approve_fill(
    approval_id: str, *, user_id: str, revision: int, application_hash: str, duration_seconds: object = None,
    until_revoked: object = False,
) -> dict[str, Any]:
    """The person's yes: exactly one of ``duration_seconds`` within the cap, or ``until_revoked=True``."""
    if until_revoked is True and duration_seconds is None:
        seconds = None
    elif until_revoked is False:
        seconds = _duration(duration_seconds)
    else:
        raise FillDurationError(_DURATION)
    from core.thread_identity import root_visible_thread_id
    from infra import credential_generations, credential_scope, saved_items
    from infra.database import write_transaction

    locked = False
    try:
        with write_transaction(None, scope='saved_fill_approve') as db:
            _lock.acquire()
            locked = True
            item = _current(approval_id, user_id, AWAITING_USER, revision, application_hash)
            credential_id = item.login_id if item.kind == LOGIN else item.item
            if credential_generations.get(db, item.kind, credential_id) != item.credential_generation:
                raise FillApprovalError(_NOT_CURRENT)
            thread_removed = db.execute('SELECT revision FROM credential_thread_removals WHERE thread_id=?',
                                        (item.thread_id,)).fetchone()
            if thread_removed is not None and item.thread_sequence < thread_removed['revision']:
                raise FillApprovalError(_NOT_CURRENT)
            choice = credential_scope.get(db, item.kind, credential_id)
            if (choice['revision'] if choice else 0) != item.scope_revision:
                raise FillApprovalError(_NOT_CURRENT)
            row = db.execute('SELECT user_id FROM threads WHERE id=?', (item.thread_id,)).fetchone()
            if (row is None or row['user_id'] != user_id or
                    root_visible_thread_id(item.thread_id, db=db) != item.root_thread_id):
                raise FillApprovalNotFound(_NO_REQUEST)
            try:
                if item.kind == LOGIN:
                    login = saved_logins.get_login(credential_id, db=db)
                    if (login.saved_by != user_id or login.status != saved_logins.STATUS_OK or
                            login.site != item.site or login.username != item.username):
                        raise FillApprovalError(_NOT_CURRENT)
                elif not saved_items.get_item(credential_id, db=db).is_set:
                    raise FillApprovalError(_NOT_CURRENT)
            except KeyStoreError:
                raise FillApprovalNotFound(_NO_REQUEST) from None
            if seconds is None:
                try:
                    credential_scope.add_standing(db, item.kind, credential_id, item.thread_id, item.site,
                                                  expected_revision=item.scope_revision)
                except ValueError:
                    raise FillApprovalError(_NOT_CURRENT) from None
        now_iso = utc_now_iso()
        if seconds is None:
            item = replace(item, state=ACTIVE, revision=item.revision + 1, updated_at=now_iso, standing=True)
            del _approvals[item.id]
        else:
            item = replace(
                item, state=ACTIVE, revision=item.revision + 1, updated_at=now_iso, duration_seconds=seconds,
                expires_at=(utc_now() + timedelta(seconds=seconds)).isoformat(),
                deadline=time.monotonic() + seconds,
            )
            _approvals[item.id] = item
    finally:
        if locked:
            _lock.release()
    _emit("fill_approved", item, {"standing": True} if seconds is None else {"duration_minutes": _minutes(seconds)})
    logger.info("saved-{} fill approved: approval {} for {}", item.kind, item.id, "until revoked" if seconds is None else f"{seconds}s")
    _notify(item)
    return _public(item)


def _end(approval_id: str, user_id: str, state: str, revision: int, application_hash: str, verb: str) -> dict[str, Any]:
    with _lock:
        item = _current(approval_id, user_id, state, revision, application_hash)
        del _approvals[item.id]
    _emit(f"fill_{verb}", item)
    logger.info("saved-{} fill {}: approval {}", item.kind, verb, item.id)
    _notify(item)
    ended = _public(item)
    ended["state"] = verb
    return ended


def deny_fill(approval_id: str, *, user_id: str, revision: int, application_hash: str) -> dict[str, Any]:
    """The person's no: the request ends and nothing is granted."""
    return _end(approval_id, user_id, AWAITING_USER, revision, application_hash, "denied")


def revoke_fill(approval_id: str, *, user_id: str, revision: int, application_hash: str) -> dict[str, Any]:
    """The person ends a live grant early; :func:`may_fill` is false from this moment."""
    return _end(approval_id, user_id, ACTIVE, revision, application_hash, "revoked")
