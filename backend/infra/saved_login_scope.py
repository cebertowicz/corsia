"""Scope and lifecycle checks for the shared in-memory fill approval store."""
from __future__ import annotations

import json
import time

from core.thread_identity import root_visible_thread_id
from infra import credential_generations, credential_scope, saved_items, saved_logins, write_effects
from infra import saved_login_fills as fills
from infra.database import get_db, write_transaction
from infra.key_store_values import KeyStoreError
from infra.own_sites import is_own_site
from infra.thread_title_constants import DEFAULT_THREAD_TITLE


def _stage_end(db, predicate, *, deleted=True):
    with fills._lock:
        prior = {item.id: item for item in fills._approvals.values() if predicate(item)}

    def finish():
        ended = fills._remove(lambda item: prior.get(item.id) is item,
                              "login_deleted" if deleted else "login_out_of_date")
        fills._ended(ended, deleted=deleted)

    write_effects.after_commit(db, finish)


def stage_credential_end(db, kind, credential_id, *, deleted=True, defer=False):
    clear = None
    if kind == fills.LOGIN:
        scope = credential_scope.get(db, kind, credential_id)
        if scope is not None:
            login = saved_logins.get_login(credential_id, db=db)
            empty = {'everyone': False, 'projects': [], 'outside': False, 'agents': []}
            if credential_scope._removed_agents(db, kind, credential_id, scope['selection'], empty):
                from host_access.browser_grant_effects import stage_site_end
                clear = stage_site_end(db, login.saved_by, login.site,
                                       'login_deleted' if deleted else 'login_out_of_date', defer=defer)
    _stage_end(db, lambda item: item.kind == kind and
               (item.login_id if kind == fills.LOGIN else item.item) == credential_id, deleted=deleted)
    return clear if defer else None


def stage_thread_end(db, thread_id):
    _stage_end(db, lambda item: item.thread_id == thread_id)


def change_scope(kind, credential_id, selection, *, expected_revision, validate=None):
    ended = []
    locked = False
    clear_site = None
    clear_count = 0
    try:
        with write_transaction(None, scope='credential_scope_change') as db:
            if validate is not None:
                validate(db)
            fills._lock.acquire()
            locked = True
            old = credential_scope.get(db, kind, credential_id)
            credential_scope.set_selection(db, kind, credential_id, selection, expected_revision=expected_revision)
            new = credential_scope.get(db, kind, credential_id)
            assert new is not None
            old_selection = old['selection'] if old else None
            if kind == fills.LOGIN and old is not None and (
                (old_selection['everyone'] and not new['selection']['everyone']) or db.execute(
                    'SELECT 1 FROM credential_scope_removals WHERE kind=? AND credential_id=? AND revision=? LIMIT 1',
                    (kind, credential_id, new['revision']),
                ).fetchone()
            ):
                from host_access.browser_grant_effects import stage_site_end
                login = saved_logins.get_login(credential_id, db=db)
                clear_site = stage_site_end(db, login.saved_by, login.site, 'scope_removed', defer=True)
                clear_count = 1
            ended = [item for item in fills._approvals.values()
                     if item.kind == kind and (item.login_id if kind == fills.LOGIN else item.item) == credential_id
                     and credential_scope.loses_access(db, old_selection, new['selection'], item.thread_id)]
        # Journal every end while holding the lock, then submit the clears together.
        for item in ended:
            if item.kind == fills.LOGIN and item.state == fills.ACTIVE:
                from host_access.browser_grant_effects import end
                def remove() -> None:
                    del fills._approvals[item.id]
                end(item, remove, 'scope_removed', schedule=clear_site is None)
                if clear_site is not None:
                    clear_count += 1
            else:
                del fills._approvals[item.id]
    finally:
        if locked:
            fills._lock.release()
        if clear_site is not None:
            for _ in range(clear_count):
                clear_site()
    fills._ended(ended, deleted=True)
    return new


def request_state(db, clean_thread, user_id, root, kind, credential_id, fields):
    """Validate and snapshot persistent state before acquiring the approval lock."""
    row = db.execute('SELECT user_id FROM threads WHERE id=?', (clean_thread,)).fetchone()
    if row is None or row['user_id'] != user_id or root_visible_thread_id(clean_thread, db=db) != root:
        raise fills.FillApprovalNotFound(fills._NO_REQUEST)
    root_row = db.execute('SELECT title FROM threads WHERE id=? AND user_id=?', (root, user_id)).fetchone()
    if root_row is None:
        raise fills.FillApprovalNotFound(fills._NO_REQUEST)
    root_agent = (root_row['title'] or '').strip() or DEFAULT_THREAD_TITLE
    try:
        if kind == fills.LOGIN:
            login = saved_logins.get_login(credential_id, db=db)
            if (login.saved_by != user_id or login.status != saved_logins.STATUS_OK or
                    login.site != fields['site'] or login.username != fields['username']):
                raise fills.FillApprovalError(fills._NOT_CURRENT)
        else:
            saved_item = saved_items.item_metadata(credential_id, db=db)
            if not saved_item.is_set or saved_item.label != fields['item_label']:
                raise fills.FillApprovalError(fills._NOT_CURRENT)
    except KeyStoreError:
        raise fills.FillApprovalNotFound(fills._NO_REQUEST) from None
    generation = credential_generations.ensure(db, kind, credential_id)
    scope_record = credential_scope.get(db, kind, credential_id)
    scope_revision = scope_record['revision'] if scope_record else 0
    thread_sequence = credential_generations.current(db)
    thread_removed = db.execute('SELECT revision FROM credential_thread_removals WHERE thread_id=?',
                                (clean_thread,)).fetchone()
    return root_agent, generation, scope_revision, thread_sequence, thread_removed


def matching_requests(db, clean_thread, root, kind, credential_id, generation, scope_revision, thread_removed, same):
    """Compare approvals under the shared lock against the persistent snapshot."""
    removed = db.execute(
        'SELECT revision FROM credential_scope_removals WHERE kind=? AND credential_id=? AND agent_id=?',
        (kind, credential_id, root),
    ).fetchone()
    matches = [item for item in fills._approvals.values() if item.thread_id == clean_thread and same(item)]
    stale = [item for item in matches if item.root_thread_id != root or
             item.credential_generation != generation or
             (thread_removed is not None and item.thread_sequence < thread_removed['revision']) or
             (removed is not None and item.scope_revision < removed['revision']) or
             (item.state == fills.AWAITING_USER and item.scope_revision != scope_revision)]
    existing = next((item for item in matches if item not in stale and item.live(time.monotonic())), None)
    return stale, existing


def may_fill(thread_id: str, login_id: str, *, db=None) -> bool:
    """Allow a current standing choice or an exact-thread timed grant for a usable login, never one for CORSIA's own
    address (C8). The approval is left as it is, for the person to end."""
    if not isinstance(thread_id, str) or not thread_id or not isinstance(login_id, str) or not login_id:
        return False
    conn = db or get_db()
    if not _approved(thread_id, login_id, conn):
        return False
    try:
        return not is_own_site(saved_logins.get_login(login_id, db=conn).site, db=conn)
    except KeyStoreError:
        return False


def _approved(thread_id: str, login_id: str, conn) -> bool:
    running = fills._context_thread()
    if running is not None and running != thread_id:
        return False
    result = credential_scope.check(conn, fills.LOGIN, login_id, thread_id)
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
    grant = live_grant(thread_id, lambda item: item.kind == fills.LOGIN and item.login_id == login_id, db=conn)
    if grant is None:
        return False
    if row['user_id'] == grant.user_id and fills._login_usable(login_id, grant.user_id):
        return True
    fills.end_for_login(login_id, deleted=False)
    return False


def live_grant(thread_id, same, *, db):
    if not isinstance(thread_id, str) or not thread_id:
        return None
    running = fills._context_thread()
    if running is not None and running != thread_id:
        return None
    now = time.monotonic()
    with fills._lock:
        grant = next((item for item in fills._approvals.values()
                      if item.state == fills.ACTIVE and item.live(now) and item.thread_id == thread_id and same(item)), None)
    if grant is None:
        return None
    credential_id = grant.login_id if grant.kind == fills.LOGIN else grant.item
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


def current_views(items):
    """Hide approvals invalidated by a credential change even if cleanup failed."""
    if not items:
        return []
    values = [{'id': item.id, 'kind': item.kind,
               'credential': item.login_id if item.kind == fills.LOGIN else item.item,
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
        (json.dumps(values), fills.AWAITING_USER),
    ).fetchall()
    current = {row['id'] for row in rows}
    return [item for item in items if item.id in current]


def validate_approval(db, item, user_id, seconds):
    credential_id = item.login_id if item.kind == fills.LOGIN else item.item
    if credential_generations.get(db, item.kind, credential_id) != item.credential_generation:
        raise fills.FillApprovalError(fills._NOT_CURRENT)
    thread_removed = db.execute('SELECT revision FROM credential_thread_removals WHERE thread_id=?',
                                (item.thread_id,)).fetchone()
    if thread_removed is not None and item.thread_sequence < thread_removed['revision']:
        raise fills.FillApprovalError(fills._NOT_CURRENT)
    choice = credential_scope.get(db, item.kind, credential_id)
    if (choice['revision'] if choice else 0) != item.scope_revision:
        raise fills.FillApprovalError(fills._NOT_CURRENT)
    row = db.execute('SELECT user_id FROM threads WHERE id=?', (item.thread_id,)).fetchone()
    if (row is None or row['user_id'] != user_id or
            root_visible_thread_id(item.thread_id, db=db) != item.root_thread_id):
        raise fills.FillApprovalNotFound(fills._NO_REQUEST)
    try:
        if item.kind == fills.LOGIN:
            login = saved_logins.get_login(credential_id, db=db)
            if (login.saved_by != user_id or login.status != saved_logins.STATUS_OK or
                    login.site != item.site or login.username != item.username):
                raise fills.FillApprovalError(fills._NOT_CURRENT)
        elif not saved_items.item_metadata(credential_id, db=db).is_set:
            raise fills.FillApprovalError(fills._NOT_CURRENT)
    except KeyStoreError:
        raise fills.FillApprovalNotFound(fills._NO_REQUEST) from None
    if seconds is None:
        try:
            credential_scope.add_standing(db, item.kind, credential_id, item.thread_id, item.site,
                                          expected_revision=item.scope_revision)
        except ValueError:
            raise fills.FillApprovalError(fills._NOT_CURRENT) from None
