"""Disposable pane Keep projections, refreshed after a Files-list response."""

from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path

from infra.database import get_db, write_transaction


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


def cached_states(db, paths: list[Path]) -> dict[Path, dict | None]:
    """Return cached full answers for canonical paths; missing keys need a cold read."""
    result: dict[Path, dict | None] = {}
    values = list(dict.fromkeys(str(path) for path in paths))
    for row in db.execute('''SELECT p.path,f.in_work_area,f.kept,f.kept_at,f.source,f.newest,f.path
                             FROM file_keep_paths p JOIN file_keep_entry_facts f ON f.path=p.entry_path
                             WHERE p.path IN (SELECT value FROM json_each(?))''', (json.dumps(values),)):
        if not row[1]:
            result[Path(row[0])] = None
        else:
            kept_at = datetime.fromisoformat(row[3].replace('Z', '+00:00')) if row[3] else None
            result[Path(row[0])] = {'kept': bool(row[2]), 'kept_at': kept_at, 'source': row[4],
                                    'last_change': datetime.fromtimestamp(row[5], timezone.utc),
                                    'entry': Path(row[6])}
    return result


def refresh_for_thread(thread_id: str) -> bool:
    """Refresh all pane entries off the response path, then notify changed rows."""
    from registry.keep_areas import WorkAreas
    from registry.keep_state import collect_marks, keep_state
    from registry.view import _artifacts_for_thread

    db = get_db()
    try:
        rows = _artifacts_for_thread(db, thread_id)
        paths = [row['path'] for row in rows if row.get('path') and '://' not in row['path']]
        resolved = {path: Path(path).expanduser().resolve(strict=False) for path in paths}
        previous = cached_states(db, list(resolved.values()))
        generation = db.execute('SELECT value FROM file_keep_generation WHERE singleton=1').fetchone()[0]
        areas = WorkAreas(db)
        locations = areas.entries_for(paths, resolved=resolved)
        marks = collect_marks(db, list(locations.values()))
        states = {}
        now = datetime.now(timezone.utc)
        for path, location in locations.items():
            entry = location[1]
            if entry not in states:
                try:
                    states[entry] = keep_state(path, db, now, areas=areas, location=location, marks=marks)
                except OSError:
                    states[entry] = None
        stamp = now.isoformat()
        values = {}
        for path, canonical in resolved.items():
            location = locations.get(path)
            state = states.get(location[1]) if location else None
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
            for row in rows:
                if resolved.get(row.get('path')) in changed:
                    notify_changed(row)
        return bool(changed)
    finally:
        db.close()
