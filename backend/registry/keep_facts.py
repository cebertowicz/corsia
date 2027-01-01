"""Disposable Keep facts from the cleanup walk; the Files list reads them and never writes them.

The nightly fill that writes them lives in ``core.file_cleanup_dates``: the
import direction runs core to registry, and the fill reads the cleanup's own
readers.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, timezone
import json
from pathlib import Path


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


def cached_states(db, paths: list[Path]) -> dict[Path, dict | None]:
    """Return cached full answers for canonical paths; missing keys need a cold read."""
    result: dict[Path, dict | None] = {}
    values = {str(path): path for path in paths}
    entries = dict(values)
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
            result[values[row[0]]] = {'kept': bool(row[2]), 'kept_at': kept_at, 'source': row[4],
                                    'last_change': datetime.fromtimestamp(row[5], timezone.utc),
                                    'entry': entry}
    return result
