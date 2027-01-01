"""Cache the nightly cleanup's walked Keep answers for the Files list.

The Files list never walks a folder, so what a folder's row shows comes from
``file_keep_entry_facts``, and this module is the only one that adds rows there.
Only folders are stored: the list reads a loose file's own time itself. A folder
the cleanup would leave alone gets no stored answer: no answer is better than a
date that won't be kept.

Approved file keep and cleanup design, project owner's decision 2026-12-01
(FK5: the Files list shows each temporary file's leave date, grouped rows included).
"""

from __future__ import annotations

from datetime import datetime, timezone
import json
import logging
from pathlib import Path
from typing import NamedTuple

from core.file_cleanup import judged_entries, repository_held
from core.file_cleanup_state import CleanupReport
from infra.darwin_resource_policy import background_disk_io
from infra.database import write_transaction
from registry.keep_areas import WorkAreas
from registry.keep_state import first_wait
from registry.keep_walk import entry_facts
from registry.view import _pane_visible_where

log = logging.getLogger(__name__)


class DatesFill(NamedTuple):
    """What one fill did, with its counts."""

    result: str
    stored: int
    unread: int


def _registrations(db, folders):
    """Read visible registrations under covered folders through the path index."""
    where, params = _pane_visible_where(every_thread=True)
    return db.execute(f'''SELECT DISTINCT i.path FROM json_each(?) folders
        CROSS JOIN artifact_identities i INDEXED BY idx_artifact_identities_keep_path
        JOIN artifact_registrations r ON r.artifact_id=i.id
        WHERE i.path>=folders.value||'/' AND i.path<folders.value||'0' AND {where}''',
        (json.dumps([str(folder) for folder in folders]), *params)).fetchall()


def _locations(db, areas: WorkAreas, entries) -> dict[str, tuple[Path, Path]]:
    """Each visible registration under these entries' folders, with its root and entry."""
    paths = [row[0] for row in _registrations(db, {entry.folder.path for entry in entries})]
    return areas.entries_for(paths, resolved={path: Path(path) for path in paths})


def refresh(db, now: datetime | None = None) -> DatesFill:
    """Walk visible folders and cache answers only while cleanup's judgment still holds."""
    now = now or datetime.now(timezone.utc)
    unread: set[Path] = set()  # entries, and whole work areas, that could not be read
    areas = WorkAreas(db)
    entries, _ = _judged(db, areas, unread)
    visible = {entry for _, entry in _locations(db, areas, entries).values()}
    if not areas.valid:
        return DatesFill('failed', 0, len(unread))
    walked = {}
    with background_disk_io():
        for entry in entries:
            if entry.path not in visible:
                continue
            try:
                if entry.path.is_dir():
                    walked[entry] = entry_facts(entry.path)
            except FileNotFoundError:
                continue
            except OSError as error:
                log.warning('Keep walk failed for %s: %r', entry.path, error)
                unread.add(entry.path)
    # The counter is read before anything the answers rest on, so a Keep or a registration that lands
    # after this line stops the write, and one that landed during the walk is read below.
    generation = db.execute('SELECT value FROM file_keep_generation WHERE singleton=1').fetchone()[0]
    # Judged again because the walk takes time: what is gone, replaced or no longer covered gets no answer.
    areas = WorkAreas(db)
    judged, standing = _judged(db, areas, unread)
    locations = _locations(db, areas, judged)
    if not areas.valid:
        return DatesFill('failed', 0, len(unread))
    current = set(judged)
    states = {}
    for entry, facts in walked.items():
        if entry not in current:
            continue
        try:
            if areas.may_be_unlisted_copy(entry.path, facts) or repository_held(entry, facts):
                continue
            states[entry.path] = standing.state(entry, facts, now)
        except FileNotFoundError:
            continue
        except OSError as error:
            log.warning('Keep read failed for %s: %r', entry.path, error)
            unread.add(entry.path)
    values = {Path(path): (location[1], location[0], states[location[1]])
              for path, location in locations.items() if location[1] in states}
    with write_transaction(db, scope='refresh_keep_entry_facts') as connection:
        entries = {str(entry) for entry, _, _ in values.values()}
        # Dropped even when the counter moved: no answer is always safe, and an old date known to be wrong is not.
        connection.execute('''DELETE FROM file_keep_entry_facts
                              WHERE path NOT IN (SELECT value FROM json_each(?))''', (json.dumps(list(entries)),))
        if connection.execute('SELECT value FROM file_keep_generation WHERE singleton=1').fetchone()[0] != generation:
            return DatesFill('changed_meanwhile', 0, len(unread))
        _write(connection, entries, values, now.isoformat())
    return DatesFill('ok', len(entries), len(unread))


def _judged(db, areas: WorkAreas, unread: set[Path]):
    """The night's own judgment of what it covers now, adding to ``unread`` what it could not list."""
    report = CleanupReport()
    judged = judged_entries(db, areas, first_wait(db), report)
    unread.update(report.unread)
    return judged


def _write(connection, entries: set[str], values, stamp: str) -> None:
    """Store the answers that differ from what is stored."""
    stored = {row[0]: tuple(row[1:]) for row in connection.execute('''
        SELECT path,root,in_work_area,kept,kept_at,source,newest FROM file_keep_entry_facts
        WHERE path IN (SELECT value FROM json_each(?))''', (json.dumps(list(entries)),))}
    mappings = dict(connection.execute('''SELECT path,entry_path FROM file_keep_paths
        WHERE path IN (SELECT value FROM json_each(?))''', (json.dumps([str(p) for p in values]),)))
    for canonical, (entry, root, state) in values.items():
        entry_key = str(entry)
        facts = (str(root), 1, int(state['kept']),
                 state['kept_at'].isoformat() if state['kept_at'] else None,
                 state['source'], state['last_change'].timestamp())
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
