"""Disposable Keep facts from the cleanup walk; the Files list reads them and never writes them."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, timezone
import json
import logging
from pathlib import Path

from infra.database import get_db, write_transaction
from infra.path_resolve import resolve_with_memo
from registry.keep_walk import folder_created

log = logging.getLogger(__name__)


def invalidate(db, path: str | Path) -> None:
    """Drop entries covering or covered by a changed path in its transaction."""
    db.execute('UPDATE file_keep_generation SET value=value+1 WHERE singleton=1')
    path = Path(path)
    ancestors = [str(path), *(str(parent) for parent in path.parents)]
    placeholders = ','.join('?' for _ in ancestors)
    db.execute(f'DELETE FROM file_keep_entry_facts WHERE path IN ({placeholders}) OR (path>=? AND path<?)',
               (*ancestors, str(path) + '/', str(path) + '0'))


def apply_keep(db, path: str, when: str, source: str) -> None:
    """Apply a committed mark to already cached covering entries atomically."""
    db.execute('UPDATE file_keep_generation SET value=value+1 WHERE singleton=1')
    mark = Path(path)
    ancestors = [str(mark), *(str(parent) for parent in mark.parents)]
    placeholders = ','.join('?' for _ in ancestors)
    rows = db.execute(f'''SELECT path,root,kept_at FROM file_keep_entry_facts
                          WHERE in_work_area=1 AND (path IN ({placeholders}) OR (path>=? AND path<?))''',
                      (*ancestors, path + '/', path + '0')).fetchall()
    for row in rows:
        entry, root = Path(row[0]), Path(row[1])
        if (mark == entry or entry in mark.parents or
                (mark in entry.parents and (mark == root or root in mark.parents))):
            db.execute('''UPDATE file_keep_entry_facts SET kept=1, kept_at=?, source=?
                          WHERE path=? AND (kept_at IS NULL OR julianday(kept_at)<julianday(?))''',
                       (when, source, str(entry), when))


def apply_entry_keeps(db, entries: Sequence[str], when: str, source: str) -> None:
    """Apply one moment's marks, each on an entry itself, to the entries already cached."""
    db.execute('UPDATE file_keep_generation SET value=value+1 WHERE singleton=1')
    db.execute('''UPDATE file_keep_entry_facts SET kept=1, kept_at=?, source=?
                  WHERE in_work_area=1 AND path IN (SELECT value FROM json_each(?))
                    AND (kept_at IS NULL OR julianday(kept_at)<julianday(?))''',
               (when, source, json.dumps(list(entries)), when))


def _is_outdated(path: Path, root: str | None) -> bool:
    """Whether a cached answer for a path inside an agent's ``scratch`` took that whole folder for one entry.

    Each thing in it is an entry of its own, under the root ``scratch``.
    """
    parts = path.parts
    roots = [str(Path(*parts[:at + 3])) for at in range(len(parts) - 3)
             if parts[at] == ".threads" and parts[at + 2] == "scratch"]
    return bool(roots) and root not in roots


def _folder_created_at(entry: Path) -> float | None:
    """The one entry fact the cache doesn't hold: one lstat; None, which only delays leaving, when it fails."""
    try:
        return folder_created(entry.lstat())
    except OSError:
        return None


def cached_states(db, paths: list[Path]) -> dict[Path, dict | None]:
    """Return cached full answers for canonical paths; missing keys need a cold read."""
    result: dict[Path, dict | None] = {}
    values = {str(path): path for path in paths}
    entries = dict(values)
    created: dict[str, float | None] = {}
    for row in db.execute('''SELECT p.path,f.in_work_area,f.kept,f.kept_at,f.source,f.newest,f.path,f.root
                             FROM file_keep_paths p JOIN file_keep_entry_facts f ON f.path=p.entry_path
                             WHERE p.path IN (SELECT value FROM json_each(?))''', (json.dumps(list(values)),)):
        if _is_outdated(values[row[0]], row[7]):
            continue
        if not row[1]:
            result[values[row[0]]] = None
        else:
            kept_at = datetime.fromisoformat(row[3].replace('Z', '+00:00')) if row[3] else None
            entry = entries.get(row[6])
            if entry is None:
                entry = entries[row[6]] = Path(row[6])
            if row[6] not in created:
                created[row[6]] = _folder_created_at(entry)
            result[values[row[0]]] = {'kept': bool(row[2]), 'kept_at': kept_at, 'source': row[4],
                                    'last_change': datetime.fromtimestamp(row[5], timezone.utc),
                                    'folder_created': created[row[6]], 'entry': entry}
    return result


def refresh_for_thread(thread_id: str) -> bool:
    """Walk every pane entry of a thread and store the facts; return whether the fill committed.

    This is the walk. No request path calls it; the nightly removal job will (not built yet).
    """
    from registry.keep_areas import WorkAreas
    from registry.keep_state import collect_marks, keep_state
    from registry.view import _pane_visible_where

    db = get_db()
    try:
        where, params = _pane_visible_where()
        rows = db.execute(f'''SELECT i.id, i.integration, i.type, i.external_id, i.path,
                                     r.parent_thread_id FROM artifact_identities i
                              JOIN artifact_registrations r ON r.artifact_id=i.id
                              WHERE {where}''', (thread_id, *params)).fetchall()
        paths = [row[4] for row in rows if row[4] and '://' not in row[4]]
        memo: dict[Path, Path] = {}
        resolved = {path: resolve_with_memo(path, memo) for path in paths}
        previous = cached_states(db, list(resolved.values()))
        generation = db.execute('SELECT value FROM file_keep_generation WHERE singleton=1').fetchone()[0]
        areas = WorkAreas(db)
        locations = areas.entries_for(paths, resolved=resolved)
        if not areas.valid:
            return False
        marks = collect_marks(db, list(locations.values()), areas=areas)
        states = {}
        now = datetime.now(timezone.utc)
        for path, location in locations.items():
            entry = location[1]
            if entry not in states:
                try:
                    states[entry] = keep_state(path, db, now, areas=areas, location=location, marks=marks)
                except OSError as error:
                    log.warning('Keep walk failed for %s: %r', entry, error)
                    states[entry] = None
        stamp = now.isoformat()
        values = {}
        for path, canonical in resolved.items():
            location = locations.get(path)
            state = states.get(location[1]) if location else None
            if location and state is None:
                continue
            entry = location[1] if location and state else canonical
            values[canonical] = (entry, location[0] if location and state else None, state)
        with write_transaction(db, scope='refresh_keep_entry_facts') as connection:
            if connection.execute('SELECT value FROM file_keep_generation WHERE singleton=1').fetchone()[0] != generation:
                return False
            entries = {str(entry) for entry, _, _ in values.values()}
            stored = {row[0]: tuple(row[1:]) for row in connection.execute('''
                SELECT path,root,in_work_area,kept,kept_at,source,newest FROM file_keep_entry_facts
                WHERE path IN (SELECT value FROM json_each(?))''', (json.dumps(list(entries)),))}
            mappings = dict(connection.execute('''SELECT path,entry_path FROM file_keep_paths
                WHERE path IN (SELECT value FROM json_each(?))''', (json.dumps([str(p) for p in values]),)))
            for canonical, (entry, root, state) in values.items():
                entry_key = str(entry)
                facts = (str(root) if root else None, int(state is not None), int(state['kept']) if state else 0,
                         state['kept_at'].isoformat() if state and state['kept_at'] else None,
                         state['source'] if state else None, state['last_change'].timestamp() if state else None)
                if stored.get(entry_key) != facts:
                    connection.execute('''INSERT INTO file_keep_entry_facts(path,root,in_work_area,kept,kept_at,source,newest,computed_at)
                        VALUES (?,?,?,?,?,?,?,?) ON CONFLICT(path) DO UPDATE SET root=excluded.root,
                        in_work_area=excluded.in_work_area, kept=excluded.kept, kept_at=excluded.kept_at,
                        source=excluded.source, newest=excluded.newest, computed_at=excluded.computed_at''',
                        (entry_key, *facts, stamp))
                    stored[entry_key] = facts
                if mappings.get(str(canonical)) != entry_key:
                    connection.execute('''INSERT INTO file_keep_paths(path,entry_path) VALUES (?,?)
                        ON CONFLICT(path) DO UPDATE SET entry_path=excluded.entry_path''', (str(canonical), entry_key))
        changed = {path for path, (_, _, state) in values.items() if previous.get(path) != state}
        if changed:
            from registry.notifications import notify_changed
            for identity, integration, kind, external_id, path, owner in rows:
                if resolved.get(path) in changed:
                    notify_changed({'id': identity, 'integration': integration, 'type': kind,
                                    'external_id': external_id, 'parent_thread_id': owner})
        return True
    finally:
        db.close()
