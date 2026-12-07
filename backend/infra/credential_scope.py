"""Persistent standing access to credentials, independent of timed fill grants.

Callers provide an authoritative thread identity, never a tool argument. A missing
row means the person has not chosen; a row with no selections is deliberately
empty. Check scope and snapshot the credential generation in one short write
transaction, read the private value outside any write transaction, then check
scope and generation again before returning it.
"""
from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass

from core.thread_identity import root_visible_thread_id


class ScopeConflict(ValueError):
    """The choice changed since it was shown."""


@dataclass(frozen=True)
class ScopeCheck:
    status: str
    standing: bool = False
    agent_id: str | None = None


def selection_value(value: object) -> dict:
    if not isinstance(value, dict) or set(value) != {'everyone', 'projects', 'outside', 'agents'}:
        raise ValueError('Invalid credential scope')
    everyone, projects, outside, agents = (value[k] for k in ('everyone', 'projects', 'outside', 'agents'))
    if not isinstance(everyone, bool) or not isinstance(outside, bool):
        raise ValueError('Invalid credential scope')
    if not isinstance(projects, list) or not isinstance(agents, list):
        raise ValueError('Invalid credential scope')
    if any(not isinstance(x, str) or not x for x in projects + agents):
        raise ValueError('Invalid credential scope')
    if len(set(projects)) != len(projects) or len(set(agents)) != len(agents):
        raise ValueError('Invalid credential scope')
    if everyone and (projects or outside or agents):
        raise ValueError('Invalid credential scope')
    return {'everyone': everyone, 'projects': sorted(projects), 'outside': outside, 'agents': sorted(agents)}


def get(db: sqlite3.Connection, kind: str, credential_id: str) -> dict | None:
    row = db.execute('SELECT selection, revision FROM credential_scopes WHERE kind=? AND credential_id=?',
                     (kind, credential_id)).fetchone()
    if row is None:
        return None
    return {'selection': selection_value(json.loads(row['selection'])), 'revision': row['revision']}


def validate_selection(db: sqlite3.Connection, selection: object, user_id: str,
                       kind: str, credential_id: str) -> None:
    """Validate selected projects and visible agents against the person's existing choice."""
    from infra.queries import thread_available_sql

    value = selection_value(selection)
    previous = get(db, kind, credential_id)
    old = previous['selection'] if previous else {'projects': [], 'agents': []}
    projects = db.execute(
        'SELECT id,status FROM projects WHERE id IN (SELECT value FROM json_each(?))',
        (json.dumps(value['projects']),),
    ).fetchall()
    agents = db.execute(
        'SELECT t.id,t.project_id,p.status AS project_status, '
        f'{thread_available_sql("t")} AS active FROM threads t '
        'LEFT JOIN projects p ON p.id=t.project_id '
        'WHERE t.user_id=? AND t.spawned_by IS NULL '
        f'AND {thread_available_sql("t", include_explicit_archives=True)} '
        'AND t.id IN (SELECT value FROM json_each(?))', (user_id, json.dumps(value['agents'])),
    ).fetchall()
    if (len(projects) != len(value['projects']) or len(agents) != len(value['agents']) or
            any(row['status'] != 'active' and row['id'] not in old['projects'] for row in projects) or
            any((not row['active'] or (row['project_id'] is not None and row['project_status'] != 'active'))
                and row['id'] not in old['agents'] for row in agents)):
        raise ValueError('Invalid credential scope')


def selection_covers(value: dict, agent_id: str, project_id: str | None) -> bool:
    return (value['everyone'] or agent_id in value['agents'] or
            (project_id is None and value['outside']) or project_id in value['projects'])


def loses_access(db: sqlite3.Connection, old: dict | None, new: dict, thread_id: str) -> bool:
    """Whether a selected agent's effective choice is removed, including temporary workers."""
    if old is None:
        return False
    root = root_visible_thread_id(thread_id, db=db)
    row = db.execute('SELECT project_id FROM threads WHERE id=?', (root,)).fetchone() if root else None
    if row is None:
        return True
    return selection_covers(old, root, row['project_id']) and not selection_covers(new, root, row['project_id'])


def _remove_lost_sites(db: sqlite3.Connection, credential_id: str, old: dict, new: dict) -> None:
    rows = db.execute(
        'SELECT DISTINCT s.agent_id,t.id AS thread_id,t.project_id FROM credential_item_sites s '
        'LEFT JOIN threads t ON t.id=s.agent_id WHERE s.credential_id=?', (credential_id,),
    ).fetchall()
    for row in rows:
        agent = row['agent_id']
        project = row['project_id']
        if row['thread_id'] is None or (selection_covers(old, agent, project) and not selection_covers(new, agent, project)):
            db.execute('DELETE FROM credential_item_sites WHERE credential_id=? AND agent_id=?',
                       (credential_id, agent))


def agents_removed(db: sqlite3.Connection, kind: str, credential_id: str, old: dict, new: dict):
    if kind == 'login':
        rows = db.execute('SELECT id,project_id FROM threads WHERE spawned_by IS NULL AND user_id='
                          '(SELECT saved_by FROM saved_logins WHERE id=?)', (credential_id,)).fetchall()
    else:
        rows = db.execute('SELECT id,project_id FROM threads WHERE spawned_by IS NULL').fetchall()
    return [row['id'] for row in rows if selection_covers(old, row['id'], row['project_id'])
            and not selection_covers(new, row['id'], row['project_id'])]


def signs_out(db: sqlite3.Connection, kind: str, credential_id: str, old: dict | None, new: dict) -> bool:
    return bool(kind == 'login' and old is not None and (
        (old['everyone'] and not new['everyone']) or agents_removed(db, kind, credential_id, old, new)))


def _mark_removed(db: sqlite3.Connection, kind: str, credential_id: str,
                  old: dict, new: dict, revision: int) -> None:
    for agent_id in agents_removed(db, kind, credential_id, old, new):
        db.execute('INSERT INTO credential_scope_removals (kind,credential_id,agent_id,revision) '
                   'VALUES (?,?,?,?) ON CONFLICT(kind,credential_id,agent_id) '
                   'DO UPDATE SET revision=excluded.revision', (kind, credential_id, agent_id, revision))


def set_selection(db: sqlite3.Connection, kind: str, credential_id: str, value: object,
                  *, expected_revision: int) -> None:
    if kind not in {'login', 'item'} or not isinstance(credential_id, str) or not credential_id:
        raise ValueError('Invalid credential')
    selected = selection_value(value)
    old = get(db, kind, credential_id)
    revision = old['revision'] if old is not None else 0
    if isinstance(expected_revision, bool) or not isinstance(expected_revision, int) or expected_revision != revision:
        raise ScopeConflict('The credential choice changed. Review it and try again.')
    from infra.credential_generations import next_revision

    new_revision = next_revision(db)
    if old is not None:
        _mark_removed(db, kind, credential_id, old['selection'], selected, new_revision)
        if kind == 'item':
            _remove_lost_sites(db, credential_id, old['selection'], selected)
    db.execute('INSERT INTO credential_scopes (kind,credential_id,selection,revision) VALUES (?,?,?,?) '
               'ON CONFLICT(kind,credential_id) DO UPDATE SET selection=excluded.selection, revision=excluded.revision',
               (kind, credential_id, json.dumps(selected, sort_keys=True), new_revision))


def remove_agent(db: sqlite3.Connection, agent_id: str) -> None:
    """Drop a deleted agent's choices and sites inside the deletion transaction."""
    from infra.credential_generations import next_revision

    rows = db.execute('SELECT kind,credential_id,selection FROM credential_scopes').fetchall()
    for row in rows:
        selection = selection_value(json.loads(row['selection']))
        if agent_id in selection['agents']:
            selection['agents'].remove(agent_id)
            db.execute('UPDATE credential_scopes SET selection=?,revision=? '
                       'WHERE kind=? AND credential_id=?',
                       (json.dumps(selection, sort_keys=True), next_revision(db), row['kind'], row['credential_id']))
    db.execute('DELETE FROM credential_item_sites WHERE agent_id=?', (agent_id,))


def add_site(db: sqlite3.Connection, item: str, agent_id: str, site: str) -> None:
    record = get(db, 'item', item)
    if record is None:
        raise ValueError('A site needs a chosen scope')
    db.execute('INSERT OR IGNORE INTO credential_item_sites (credential_id,agent_id,site) VALUES (?,?,?)',
               (item, agent_id, site))
    from infra.credential_generations import next_revision

    db.execute('UPDATE credential_scopes SET revision=? WHERE kind=? AND credential_id=?',
               (next_revision(db), 'item', item))


def add_standing(db: sqlite3.Connection, kind: str, credential_id: str, thread_id: str,
                 site: str | None, *, expected_revision: int) -> None:
    """Apply a person's standing approval in the caller's write transaction."""
    from infra.saved_logins import normalized_site

    current = check(db, kind, credential_id, thread_id)
    if current.agent_id is None or current.status == 'unavailable':
        raise ValueError('The agent is no longer available')
    from infra.queries import thread_available_sql

    visible = db.execute(
        'SELECT 1 FROM threads t LEFT JOIN projects p ON p.id=t.project_id '
        f'WHERE t.id=? AND {thread_available_sql("t")} '
        "AND (t.project_id IS NULL OR p.status='active')", (current.agent_id,),
    ).fetchone()
    if visible is None:
        raise ValueError('The agent is no longer available')
    if kind == 'item':
        if site is None:
            raise ValueError('A site is required')
        site = normalized_site(site)
    record = get(db, kind, credential_id)
    selection: dict = record['selection'] if record else {
        'everyone': False, 'projects': [], 'outside': False, 'agents': [],
    }
    if current.status != 'inside' and not selection['everyone']:
        selection['agents'] = sorted(set(selection['agents']) | {current.agent_id})
    set_selection(db, kind, credential_id, selection, expected_revision=expected_revision)
    if kind == 'item' and site is not None:
        add_site(db, credential_id, current.agent_id, site)


def check(db: sqlite3.Connection, kind: str, credential_id: str, thread_id: str, *, site: str | None = None) -> ScopeCheck:
    root = root_visible_thread_id(thread_id, db=db)
    if root is None:
        return ScopeCheck('unavailable')
    row = db.execute('SELECT t.user_id,t.project_id,p.status FROM threads t '
                     'LEFT JOIN projects p ON p.id=t.project_id WHERE t.id=?', (root,)).fetchone()
    if row is None or (row['project_id'] is not None and row['status'] is None):
        return ScopeCheck('unavailable', agent_id=root)
    if row['project_id'] is not None and row['status'] != 'active':
        return ScopeCheck('outside', agent_id=root)
    record = get(db, kind, credential_id)
    if record is None:
        return ScopeCheck('not_chosen', agent_id=root)
    value = record['selection']
    inside = selection_covers(value, root, row['project_id'])
    if not inside:
        return ScopeCheck('outside', agent_id=root)
    standing = kind == 'login' or (site is not None and db.execute(
        'SELECT 1 FROM credential_item_sites WHERE credential_id=? AND agent_id=? AND site=?',
        (credential_id, root, site),
    ).fetchone() is not None)
    return ScopeCheck('inside', standing, root)
