"""Note newly unranked Activity items for scope coordinators."""
from __future__ import annotations

import json
import sqlite3
import traceback
from datetime import datetime, timezone

from loguru import logger
from infra.passive_changes import REOFFER_UNWRITTEN, append_thread_context_note
from infra.conductor import WORKSPACE_SCOPE, get_scope_coordinator
from infra.database import get_db, write_transaction
from infra.product_events import emit_product_event
from plans.public import thread_paused_since

# The note lands in the ranker's context on its next turn, and attention_rank returns every
# item, so the key list only names what arrived. 500 characters (about a dozen task keys,
# a few hundred tokens at most) keeps a burst of arrivals to one short line in that context.
KEYS_MAX_CHARS = 500

# Scope -> the last failure logged for it, so a scope that keeps failing logs once until its
# failure changes or it recovers, not once a sweep.
_failing: dict[str, str] = {}


def _scopes(db):
    """Yield the designated rankers and their owners."""
    workspace = get_scope_coordinator(WORKSPACE_SCOPE, db=db)
    if workspace:
        row = db.execute('SELECT user_id FROM threads WHERE id=?', (workspace,)).fetchone()
        if row:
            yield row['user_id'], None, workspace
    for row in db.execute("SELECT t.user_id, p.id, p.conductor_thread_id FROM projects p "
                          "JOIN threads t ON t.id=p.conductor_thread_id "
                          "WHERE COALESCE(p.status,'active')!='archived'"):
        yield row['user_id'], row['id'], row['conductor_thread_id']


def _instant(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
    except ValueError:
        return None
    return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed


def _last_nudge(db, user_id, scope) -> tuple[str | None, frozenset[str]]:
    """The last note's time and the queue keys it saw; (None, empty) before the first."""
    row = db.execute('SELECT last_enqueued_at, seen_keys FROM activity_rank_nudges '
                     'WHERE user_id=? AND scope=?', (user_id, scope)).fetchone()
    if not row:
        return None, frozenset()
    if _instant(row[0]) is None:
        raise ValueError('invalid activity nudge timestamp')
    seen = json.loads(row[1])
    if not isinstance(seen, list):
        raise ValueError('invalid activity nudge keys')
    return row[0], frozenset(seen)


def _read_scope(read_db, user_id: str, project_id: str | None, thread_id: str, now: str) -> dict | None:
    """Read one scope's queue and return the note it is due, or None; never writes."""
    from api.attention import activity_queue

    if _instant(now) is None:
        raise ValueError('invalid activity sweep timestamp')
    scope = project_id or WORKSPACE_SCOPE
    last, seen = _last_nudge(read_db, user_id, scope)
    rows, ranker, _ = activity_queue(
        read_db, user_id, project_id=project_id, view='activity', draft_subjects=False,
    )
    new_keys = sorted(row['key'] for row in rows if row['rank'] is None and row['key'] not in seen)
    if not ranker or ranker['thread_id'] != thread_id or not new_keys:
        return None
    # Stamp the whole queue, so a key that leaves and returns is new again.
    return {
        'user_id': user_id, 'project_id': project_id, 'thread_id': thread_id,
        'last': last, 'seen': sorted(seen), 'new_keys': new_keys,
        'keys': sorted(row['key'] for row in rows),
        'unranked': sum(row['rank'] is None for row in rows),
    }


# The note and its deduplication stamp commit together, only if no other sweep stamped
# the scope since its queue was read.
def _write_note(db, due: dict, now: str) -> bool:
    user_id, project_id, thread_id = due['user_id'], due['project_id'], due['thread_id']
    scope = project_id or WORKSPACE_SCOPE
    new_keys = due['new_keys']
    new = len(new_keys)
    with write_transaction(db, scope='activity_rank_nudge') as tx:
        # Another sweep may have nudged this scope while the queue was read.
        if _last_nudge(tx, user_id, scope) != (due['last'], frozenset(due['seen'])):
            return False
        key_list = ', '.join(new_keys)
        if len(key_list) > KEYS_MAX_CHARS:
            key_list = key_list[:KEYS_MAX_CHARS - 1].rstrip() + '…'
        items = 'item' if new == 1 else 'items'
        summary = (f'Activity: {new} new {items} waiting on the person, auto-ordered by urgency '
                   f'(keys: {key_list}). Review the order with attention_rank (tools_load names=["attention_rank"]) '
                   'when you next work through Activity.')
        append_thread_context_note(tx, thread_id=thread_id, summary=summary,
                                   details={'chip': None, 'kind': 'activity_rank', REOFFER_UNWRITTEN: True})
        tx.execute('INSERT INTO activity_rank_nudges(user_id,scope,last_enqueued_at,seen_keys) VALUES(?,?,?,?) '
                   'ON CONFLICT(user_id,scope) DO UPDATE SET last_enqueued_at=excluded.last_enqueued_at, '
                   'seen_keys=excluded.seen_keys', (user_id, scope, now, json.dumps(due['keys'])))
    emit_product_event('activity_rank', 'digest', thread_id=thread_id, user_id=user_id,
                       properties={'scope_kind': 'project' if project_id else 'workspace',
                                   'unranked': due['unranked'], 'new': new})
    return True


def _enqueue_if_due(read_db, db, user_id: str, project_id: str | None, thread_id: str, now: str) -> bool:
    due = _read_scope(read_db, user_id, project_id, thread_id, now)
    return due is not None and _write_note(db, due, now)


def _failed(scope: str, failure: str) -> None:
    if _failing.get(scope) != failure:
        logger.exception('activity ranking digest failed for scope {}; logged once until it changes', scope)
        _failing[scope] = failure


def _recovered(scope: str) -> None:
    if _failing.pop(scope, None) is not None:
        logger.info('activity ranking digest recovered for scope {}', scope)


class ActivityRankingSource:
    kind = 'activity_ranking'

    def prepare(self, now: str, *, db) -> list[str]:
        """Record passive notes and return no threads for the runner to drive.

        The runner's own sweep passes ``db=None``: reads take the pooled connection, and each
        scope's write owns its transaction.
        """
        read_db = db if db is not None else get_db()
        for user_id, project_id, thread_id in list(_scopes(read_db)):
            scope = project_id or WORKSPACE_SCOPE
            # Leave paused lanes unstamped so the first sweep after unpause can note new items.
            if thread_paused_since(read_db, thread_id) is not None:
                continue
            try:
                _enqueue_if_due(read_db, db, user_id, project_id, thread_id, now)
            except Exception as exc:  # A failed scope retries on the next sweep; other scopes still drive.
                _failed(scope, f'{type(exc).__name__}: {exc}')
                continue
            _recovered(scope)
        return []

    def prepare_read(self, now: str, *, db) -> list[dict]:
        """Read every unpaused scope's due note, or its failure; a helper process may run this.

        Scopes are independent: a note's write touches only its own scope's stamp and the
        ranker's context journal, neither of which another scope's queue reads.
        """
        scopes = []
        for user_id, project_id, thread_id in list(_scopes(db)):
            # Leave paused lanes unstamped so the first sweep after unpause can note new items.
            if thread_paused_since(db, thread_id) is not None:
                continue
            entry: dict = {'scope': project_id or WORKSPACE_SCOPE, 'due': None, 'failure': None}
            try:
                entry['due'] = _read_scope(db, user_id, project_id, thread_id, now)
            except sqlite3.OperationalError as exc:
                if 'readonly' in str(exc):
                    raise  # A query-only reader refused a write: the server must run this step.
                entry['failure'] = f'{type(exc).__name__}: {exc}'
                entry['detail'] = traceback.format_exc()
            except Exception as exc:  # A failed scope retries on the next sweep; other scopes still drive.
                entry['failure'] = f'{type(exc).__name__}: {exc}'
                entry['detail'] = traceback.format_exc()
            scopes.append(entry)
        return scopes

    def prepare_apply(self, now: str, scopes: list[dict], *, db) -> list[str]:
        """Write each due note, keeping the log-once failure state in this process."""
        for entry in scopes:
            scope = entry['scope']
            if entry['failure'] is not None:
                if _failing.get(scope) != entry['failure']:
                    logger.error('activity ranking digest failed for scope {}; logged once until it changes\n{}',
                                 scope, entry.get('detail') or entry['failure'])
                    _failing[scope] = entry['failure']
                continue
            try:
                if entry['due'] is not None:
                    _write_note(db, entry['due'], now)
            except Exception as exc:  # A failed scope retries on the next sweep; other scopes still drive.
                _failed(scope, f'{type(exc).__name__}: {exc}')
                continue
            _recovered(scope)
        return []

    def due(self, _now: str, *, db) -> list:
        return []

    def settle(self, *_args, **_kwargs) -> None:
        return None
