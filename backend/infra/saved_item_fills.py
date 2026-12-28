"""The person's timed yes before an agent's saved item is filled into a page.

A saved item (``infra.saved_items``) is approved exactly as a saved login is:
the same timed-approval store, decisions, list, durations and events in
``infra.saved_login_fills``. Standing access is the stored credential choice
and its approved item sites. Only what names the item lives
here: :func:`request_item_fill` raises its request, :func:`granted_site` reads
its grant, and :func:`end_for_item` ends its approvals when its value is
cleared or its entry removed. :func:`usable_item` checks an item for a script
that uses it (``automation.script_items``).

A login is filled only on the site it was saved for. An item has no site of
its own, so its request carries the https origin of the frame holding the
field the agent named, and the person's grant is for that site alone.
Requests and timed grants match the exact thread, item and site; asking again
on that site returns the waiting or live approval.

Nothing here reads or holds an item's value.
"""

from __future__ import annotations

from typing import Any

import infra.saved_items as saved_items  # mypy resolves a new submodule only this way
from infra import saved_login_fills, saved_login_scope, saved_logins
from infra.key_store_values import KeyStoreError
from infra.own_sites import is_own_site
from infra.saved_fill_identity import FillApprovalError, context_thread, duration, for_corsia_itself, own_thread
from infra.saved_login_fills import ITEM

_NOT_SECURE = "A saved item is filled only on a site whose address starts with https://."
_OWN_SITE = "{label} wasn't filled: this page is CORSIA itself, where only the person enters saved items."
_UNSET = 'The saved item "{label}" has no value yet. The person sets it in Settings › Credentials.'


def _same(name: str):
    return lambda approval: approval.kind == ITEM and approval.item == name


def usable_item(thread_id: str, name: str, *, db=None) -> saved_items.SavedItem:
    """The saved item the thread may use, refused when it isn't the person's own saved item or has no value."""
    own_thread(thread_id)
    try:
        item = saved_items.item_metadata(name, db=db) if db is not None else saved_items.get_item(name)
    except KeyStoreError as exc:
        raise FillApprovalError(str(exc)) from None
    if not item.is_set:
        raise FillApprovalError(_UNSET.format(label=item.label))
    return item


def request_item_fill(thread_id: str, name: str, site: str, *, requested_seconds: object = None) -> dict[str, Any]:
    """Ask the person to approve this thread filling this saved item on ``site``; return the request.

    ``site`` is the https origin of the frame holding the field, read by the fill executor. CORSIA's own
    address is refused (C8), before the person is asked. The duration
    rules are :func:`infra.saved_login_fills.request_fill`'s: an agent never asks for a standing grant.
    """
    requested = None if requested_seconds is None else duration(requested_seconds)
    clean_thread = own_thread(thread_id)
    try:
        item = saved_items.get_item(name)
    except KeyStoreError as exc:
        raise FillApprovalError(str(exc)) from None
    try:
        clean_site = saved_logins.normalized_site(site)
    except KeyStoreError:
        raise FillApprovalError(_NOT_SECURE) from None
    if for_corsia_itself(clean_site):
        raise FillApprovalError(_OWN_SITE.format(label=item.label))
    if not item.is_set:
        raise FillApprovalError(_UNSET.format(label=item.label))
    return saved_login_fills.open_request(
        clean_thread, saved_login_fills.thread_record(clean_thread), requested,
        lambda approval: _same(item.name)(approval) and approval.site == clean_site,
        kind=ITEM, login_id=None, item=item.name, item_label=item.label, site=clean_site, username="",
    )


def granted_site(thread_id: str, name: str, *, site: str | None = None, db=None) -> str | None:
    """A standing site or exact-thread timed grant, while the item is still fillable; never CORSIA's own address (C8).
    The approval is left as it is, for the person to end."""
    from infra import credential_scope
    from infra.database import get_db

    if not isinstance(name, str) or not name or not isinstance(thread_id, str) or not thread_id:
        return None
    if context_thread() not in (None, thread_id):
        return None
    try:
        clean_site = saved_logins.normalized_site(site) if site is not None else None
    except KeyStoreError:
        return None
    conn = db or get_db()
    decision = credential_scope.check(conn, ITEM, name, thread_id, site=clean_site)
    if decision.status == 'unavailable':
        return None
    try:
        usable = saved_items.item_metadata(name, db=conn).is_set
    except KeyStoreError:
        usable = False
    if not usable:
        end_for_item(name)
        return None
    if clean_site is None:
        return None
    if not decision.standing and saved_login_scope.live_grant(
        thread_id, lambda approval: _same(name)(approval) and approval.site == clean_site,
        db=conn,
    ) is None:
        return None
    try:
        return None if is_own_site(clean_site, db=conn) else clean_site
    except KeyStoreError:
        return None


def stage_end_for_item(db, name: str) -> None:
    """End an item's approvals only if the enclosing credential write commits."""
    saved_login_scope.stage_credential_end(db, ITEM, name)


def end_for_item(name: str) -> None:
    """End the item's in-memory requests and timed grants (``fill_revoked``).

    Credential writes call :func:`stage_end_for_item` to end them on commit; this
    immediate path is used when a read finds the item is no longer fillable.
    """
    saved_login_fills.end_where(_same(name), deleted=True)
