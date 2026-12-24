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

from infra.saved_login_fill_public import public as _public_row
from infra import product_events, saved_logins
from infra.key_store_values import KeyStoreError
from infra.saved_fill_identity import (
    DURATION_REFUSAL as _DURATION, MAX_GRANT_SECONDS as MAX_GRANT_SECONDS, MIN_GRANT_SECONDS as MIN_GRANT_SECONDS,
    FillApprovalError as FillApprovalError, FillApprovalNotFound as FillApprovalNotFound,
    FillApprovalNotTheirs as FillApprovalNotTheirs, FillDurationError as FillDurationError,
    FillLoginOutOfDate as FillLoginOutOfDate,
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
        return self.state == ACTIVE and self.deadline is not None and now < self.deadline


_lock = threading.RLock()
_approvals: dict[str, _Approval] = {}


def _prune(now: float) -> list[_Approval]:
    """Drop what has run out and return it; a grant whose end fails stays, not live, for the next prune."""
    from host_access.browser_grant_effects import end
    expired = []
    for item in [item for item in _approvals.values() if not item.live(now)]:
        try:
            end(item, lambda: _approvals.pop(item.id), "expired")
            expired.append(item)
        except Exception as exc:  # noqa: BLE001 - one profile's record must not fail every person's reads
            logger.warning("saved-login grant end retried at the next prune: approval {} ({})", item.id, type(exc).__name__)
    return expired


def _emit(action: str, item: _Approval, properties: dict[str, Any] | None = None) -> None:
    """Count a fill transition (thread, minutes; never site, username or id). Called outside the lock."""
    product_events.emit_product_event("saved_login", action, thread_id=item.thread_id, properties=properties)


def _emit_expired(expired: list[_Approval]) -> None:
    """A grant is recorded as expired when the next read drops it; a restart first drops it uncounted."""
    for item in expired:
        _emit("fill_expired", item)


def _expire_deadline(approval_id: str) -> None:
    with _lock:
        item = _approvals.get(approval_id)
        expired = _prune(time.monotonic()) if item is not None and not item.live(time.monotonic()) else []
    _emit_expired(expired)
    for item in expired:
        _notify(item)


def _minutes(seconds: int) -> int | float:
    return seconds // 60 if seconds % 60 == 0 else round(seconds / 60, 2)


def _login_usable(login_id: str, user_id: str) -> bool:
    """Not out of date, and saved by the person whose agent holds the grant."""
    try:
        login = saved_logins.get_login(login_id)
    except KeyStoreError:
        return False
    return login.status == saved_logins.STATUS_OK and login.saved_by == user_id


def _remove(predicate, cause: str) -> list[_Approval]:
    with _lock:
        ended = [item for item in _approvals.values() if predicate(item)]
        for item in ended:
            if item.state == ACTIVE:
                from host_access.browser_grant_effects import end
                end(item, lambda: _approvals.pop(item.id), cause)
            else:
                del _approvals[item.id]
    return ended


def end_for_login(login_id: str, *, deleted: bool) -> None:
    """End every request and timed grant for the login: ``fill_revoked`` on a delete,
    ``fill_expired`` when it goes out of date. The paths that make a login unusable call this as they do,
    so a re-save can't revive a grant."""
    _ended(_remove(lambda item: item.kind == LOGIN and item.login_id == login_id,
                   "login_deleted" if deleted else "login_out_of_date"), deleted)


def _ask_left(items: list[_Approval], how: str, by: str) -> None:
    from plans.public import ask_place_settle  # waiting requests left Activity (a grant is no ask): outside the lock
    for item in items:
        ask_place_settle.fill_ended(item, how=how, by=by)


def _ended(ended: list[_Approval], deleted: bool) -> None:
    _ask_left([item for item in ended if item.state == AWAITING_USER], "settled_elsewhere", "platform")
    for item in ended:
        _emit("fill_revoked" if deleted else "fill_expired", item)
        logger.info("saved-{} fill ended with its {}: approval {}", item.kind, item.kind, item.id)
        _notify(item)


def _public(item: _Approval) -> dict[str, Any]:
    """What the person's surface shows: never the login's secret."""
    return _public_row(item, MAX_GRANT_SECONDS)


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
    from infra.database import write_transaction
    from infra.saved_login_scope import matching_requests, request_state

    user_id, root, agent = record
    kind = fields.get('kind', LOGIN)
    credential_id = fields.get('login_id') if kind == LOGIN else fields.get('item')
    locked = False
    replaced: list[_Approval] = []
    try:
        with write_transaction(None, scope='saved_fill_request') as db:
            root_agent, generation, scope_revision, thread_sequence, thread_removed = request_state(
                db, clean_thread, user_id, root, kind, credential_id, fields)
            _lock.acquire()
            locked = True
            stale, existing = matching_requests(
                db, clean_thread, root, kind, credential_id, generation, scope_revision, thread_removed, same)
        now_iso = utc_now_iso()
        expired = _prune(time.monotonic())
        for old in stale:
            if old.id in _approvals:
                if old.state == ACTIVE:
                    from host_access.browser_grant_effects import end
                    end(old, lambda: _approvals.pop(old.id), "login_out_of_date")
                else:
                    replaced.append(_approvals.pop(old.id))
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
    _ask_left(replaced, "settled_elsewhere", "platform")
    _emit_expired(expired)
    if existing is not None:
        return _public(existing)
    _emit("fill_requested", item, None if requested is None else {"requested_minutes": _minutes(requested)})
    logger.info("saved-{} fill requested: approval {} thread {}", item.kind, item.id, clean_thread)
    _notify(item)
    return _public(item)


def end_where(same, *, deleted: bool) -> None:
    """End every request and grant ``same`` matches, as :func:`end_for_login` does. For ``infra.saved_item_fills``."""
    _ended(_remove(same, "login_deleted" if deleted else "login_out_of_date"), deleted)


def listed(user_id: str, root_thread_id: str | None = None) -> list[dict[str, Any]]:
    """This person's waiting requests and live timed grants, oldest first; one chat's when a root is named."""
    from infra.saved_login_scope import current_views

    with _lock:
        expired = _prune(now := time.monotonic())
        items = [
            item for item in _approvals.values()
            if item.user_id == user_id and item.live(now)
            and (root_thread_id is None or root_thread_id in (item.root_thread_id, item.thread_id))
        ]
    _emit_expired(expired)
    items = current_views(items)
    items.sort(key=lambda item: (item.created_at, item.id))
    return [_public(item) for item in items]


def get(approval_id: str, *, user_id: str) -> dict[str, Any]:
    """One of this person's requests or grants, or :class:`FillApprovalNotFound`."""
    from infra.saved_login_scope import current_views

    with _lock:
        expired = _prune(time.monotonic())
        item = _approvals.get(approval_id)
    _emit_expired(expired)
    if item is None or item.user_id != user_id or not current_views([item]):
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
    from infra.database import write_transaction
    from infra.saved_login_scope import validate_approval

    locked = False
    try:
        with write_transaction(None, scope='saved_fill_approve') as db:
            _lock.acquire()
            locked = True
            item = _current(approval_id, user_id, AWAITING_USER, revision, application_hash)
            validate_approval(db, item, user_id, seconds)
        now_iso = utc_now_iso()
        if seconds is None:
            item = replace(item, state=ACTIVE, revision=item.revision + 1, updated_at=now_iso)
            del _approvals[item.id]
        else:
            item = replace(
                item, state=ACTIVE, revision=item.revision + 1, updated_at=now_iso, duration_seconds=seconds,
                expires_at=(utc_now() + timedelta(seconds=seconds)).isoformat(),
                deadline=time.monotonic() + seconds,
            )
            from host_access.browser_grant_effects import arm_and_schedule
            arm_and_schedule(item, _expire_deadline)
            _approvals[item.id] = item
    finally:
        if locked:
            _lock.release()
    _ask_left([item], "acted", "person")  # it was waiting: _current took it in AWAITING_USER
    _emit("fill_approved", item, {"standing": True} if seconds is None else {"duration_minutes": _minutes(seconds)})
    logger.info("saved-{} fill approved: approval {} for {}", item.kind, item.id, "until revoked" if seconds is None else f"{seconds}s")
    _notify(item)
    return _public(item)


def _end(approval_id: str, user_id: str, state: str, revision: int, application_hash: str, verb: str) -> dict[str, Any]:
    with _lock:
        item = _current(approval_id, user_id, state, revision, application_hash)
        if item.state == ACTIVE:
            from host_access.browser_grant_effects import end
            end(item, lambda: _approvals.pop(item.id), verb)
        else:
            del _approvals[item.id]
    _ask_left([item] if state == AWAITING_USER else [], "acted", "person")
    _emit(f"fill_{verb}", item)
    logger.info("saved-{} fill {}: approval {}", item.kind, verb, item.id)
    _notify(item)
    return {**_public(item), "state": verb}


def deny_fill(approval_id: str, *, user_id: str, revision: int, application_hash: str) -> dict[str, Any]:
    """The person's no: the request ends and nothing is granted."""
    return _end(approval_id, user_id, AWAITING_USER, revision, application_hash, "denied")


def revoke_fill(approval_id: str, *, user_id: str, revision: int, application_hash: str) -> dict[str, Any]:
    """The person ends a live grant early; :func:`may_fill` is false from this moment."""
    return _end(approval_id, user_id, ACTIVE, revision, application_hash, "revoked")
