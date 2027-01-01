"""The nightly fill of the Files list's cached answers for folders.

The Files list never walks a folder, so what a folder's row shows comes from
``file_keep_entry_facts``, and this module is the only writer of its rows:
after a night's removals it walks every covered folder that has a visible row
in any Files list, and stores what the walk found. An entry the night leaves
alone -- a link, one that is, holds or sits in a Git repository, or one that
may be an unlisted working copy -- gets no stored answer, and a stored answer
this fill no longer stands behind is removed in the same write, because no
answer is better than an old one.

Approved file keep and cleanup design, project owner's decision 2026-12-01
(FK5: the Files list shows each temporary file's leave date, grouped rows included).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime, timezone
import json
import logging
import os
from pathlib import Path
import stat
from typing import NamedTuple

from core.file_cleanup_judge import WorkFolder, in_repository, open_folder
from infra.darwin_resource_policy import background_disk_io
from infra.database import write_transaction
from infra.path_resolve import resolve_with_memo
from registry.keep_areas import AGENT_WORK_FOLDERS, WorkAreas
from registry.keep_facts import cached_states
from registry.keep_state import collect_marks, first_wait
from registry.keep_walk import EntryFacts, entry_facts

log = logging.getLogger(__name__)

#: Attempts at the check-and-write after the walk: three rides out a burst of
#: registrations landing while the write is prepared, and gives the night up
#: quickly rather than fight a registry that will not hold still.
_ATTEMPTS = 3


class DatesFill(NamedTuple):
    """What one fill did: ``ok``, ``changed_meanwhile`` or ``failed``, with its counts."""

    result: str
    stored: int
    unread: int


def covered_registrations(db) -> list:
    """Every visible Files-list registration whose entry belongs to an agent the cleanup covers.

    Selection is by where the file is, not by whose list holds it: a finished
    helper's files are often listed by its starter. The narrowing happens on the
    stored path before anything is resolved, so the cost follows the covered
    files and not everything registered. An agent the cleanup does not cover
    gets no stored answer, because nothing leaves its folders; when the cleanup
    starts for everything, the same code covers everything with no change.
    """
    from registry.view import _pane_visible_where

    wait = first_wait(db)
    where, params = _pane_visible_where(every_thread=True)
    rows = db.execute(f'''SELECT i.id, i.integration, i.type, i.external_id, i.path,
                                 r.parent_thread_id FROM artifact_identities i
                          JOIN artifact_registrations r ON r.artifact_id=i.id
                          WHERE {where}''', params).fetchall()
    if wait.everything:
        return rows
    return [row for row in rows
            if row[4] and '://' not in row[4] and _under(row[4], wait.finished)]


def _under(path: str, finished: frozenset[str]) -> bool:
    """Whether a stored path sits in one of the finished helpers' own folders."""
    return any(f'/.threads/{agent}/' in path for agent in finished)


def refresh(db, rows: Sequence, now: datetime | None = None) -> DatesFill:
    """Walk every selected registration's entry and store the facts.

    The walk happens first and alone, so a busy install's registrations do not
    throw it away; the Keep generation counter is read after it, and if the
    counter still moves before the write, only the part after the walk is
    repeated, up to ``_ATTEMPTS`` times in all. ``rows`` are registration rows
    as ``covered_registrations`` returns them.
    """
    from registry.keep_state import keep_state  # Read at call time, as the night's readers are.

    now = now or datetime.now(timezone.utc)
    paths = list(dict.fromkeys(row[4] for row in rows if row[4] and '://' not in row[4]))
    memo: dict[Path, Path] = {}
    resolved = {path: resolve_with_memo(path, memo) for path in paths}
    previous = cached_states(db, list(resolved.values()))
    areas = WorkAreas(db)
    if not areas.valid:
        return DatesFill('failed', 0, 0)
    locations = areas.entries_for(paths, resolved=resolved)
    with background_disk_io():  # The walk is the fill's disk work; its writes ride at normal priority.
        walked, unread = _walk({location[1] for location in locations.values()})
    alone = _left_alone(areas, locations, walked)
    return _store(db, rows, resolved, locations, walked, alone, previous, areas, keep_state, now, unread)


def _walk(entries: Iterable[Path]) -> tuple[dict[Path, EntryFacts], int]:
    """Every entry's filesystem facts, walked before anything reads the counter.

    An entry whose walk failed gets no answer, and its stored one goes.
    """
    walked: dict[Path, EntryFacts] = {}
    unread = 0
    for entry in entries:
        try:
            walked[entry] = entry_facts(entry)
        except OSError as error:
            log.warning('Keep walk failed for %s: %r', entry, error)
            unread += 1
    return walked, unread


def _left_alone(areas: WorkAreas, locations: Mapping[str, tuple[Path, Path]],
                walked: Mapping[Path, EntryFacts]) -> set[Path]:
    """The entries the night leaves alone, which get no stored answer.

    The night's own readers say what it leaves: a link stays wherever it leads,
    so nobody could keep it; an entry that is, holds or sits in a Git
    repository is held by its remover; and one that may be an unlisted working
    copy is left like one (``core.file_cleanup._due`` and
    ``core.file_cleanup_judge``).
    """
    tops: dict[Path, bool] = {}
    alone: set[Path] = set()
    for location in locations.values():
        entry = location[1]
        if entry in alone or entry not in walked:
            continue
        try:
            if (stat.S_ISLNK(entry.lstat().st_mode) or walked[entry].repository
                    or _in_repository(areas, location, tops)
                    or areas.may_be_unlisted_copy(entry, walked[entry])):
                alone.add(entry)
        except OSError as error:
            log.warning('Keep read failed for %s: %r', entry, error)
            alone.add(entry)
    return alone


def _in_repository(areas: WorkAreas, location: tuple[Path, Path], tops: dict[Path, bool]) -> bool:
    """Whether the night's listing would call this entry part of a Git repository."""
    folder = _work_folder(areas, location[0])
    if folder is None:
        return False
    if folder.path not in tops:
        with open_folder(folder) as fd:
            tops[folder.path] = in_repository(folder, fd, os.listdir(fd))
    return tops[folder.path]


def _work_folder(areas: WorkAreas, root: Path) -> WorkFolder | None:
    """The night's work folder for a placement root; None for a place no night lists."""
    for scope in sorted(areas.scopes, key=lambda path: len(path.parts), reverse=True):
        try:
            parts = root.relative_to(scope).parts
        except ValueError:
            continue
        if parts == ('working',) or (parts[0] == '.threads' and len(parts) in (2, 3)
                                     and (len(parts) == 2 or parts[2] in AGENT_WORK_FOLDERS)):
            return WorkFolder(scope, parts, parts[1] if parts[0] == '.threads' else None)
    return None


def _store(db, rows, resolved, locations, walked, alone, previous, areas, keep_state,
           now: datetime, unread: int) -> DatesFill:
    """Work out the answers from the walked facts and store them, once the counter holds still."""
    stamp = now.isoformat()
    for _ in range(_ATTEMPTS):
        generation = db.execute('SELECT value FROM file_keep_generation WHERE singleton=1').fetchone()[0]
        marks = collect_marks(db, list(locations.values()), areas=areas)
        states = _states(db, locations, walked, alone, marks, areas, keep_state, now)
        values = _values(resolved, locations, states)
        with write_transaction(db, scope='refresh_keep_entry_facts') as connection:
            if connection.execute('SELECT value FROM file_keep_generation WHERE singleton=1').fetchone()[0] != generation:
                continue  # The registry moved while the answers were worked out; read it again.
            stored = _write(connection, values, stamp)
        changed = {path for path, (_, _, state) in values.items() if previous.get(path) != state}
        if changed:
            _notify(rows, resolved, changed)
        return DatesFill('ok', stored, unread)
    return DatesFill('changed_meanwhile', 0, unread)


def _states(db, locations, walked, alone, marks, areas, keep_state, now: datetime) -> dict[Path, dict]:
    """Each stored entry's answer, worked out from the walked facts; a read failure leaves no answer."""
    states: dict[Path, dict] = {}
    for path, location in locations.items():
        entry = location[1]
        if entry in states or entry in alone or entry not in walked:
            continue
        try:
            states[entry] = keep_state(path, db, now, areas=areas, location=location, marks=marks,
                                       facts={entry: walked[entry]})
        except OSError as error:
            log.warning('Keep walk failed for %s: %r', entry, error)
    return states


def _values(resolved, locations, states) -> dict[Path, tuple[Path, Path | None, dict | None]]:
    """Each resolved path's row: its entry, the entry's root, and its answer."""
    values: dict[Path, tuple[Path, Path | None, dict | None]] = {}
    for path, canonical in resolved.items():
        location = locations.get(path)
        if location is None:
            values[canonical] = (canonical, None, None)
        elif (state := states.get(location[1])) is not None:
            values[canonical] = (location[1], location[0], state)
    return values


def _write(connection, values, stamp: str) -> int:
    """Store the answers, and drop every stored one this fill does not stand behind."""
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
    # This fill is the only writer of new rows, so a stored entry it no longer
    # stands behind -- its helper was started again, or it now holds a
    # repository, or its walk failed -- is removed here with the new answers.
    connection.execute('''DELETE FROM file_keep_entry_facts
                          WHERE path NOT IN (SELECT value FROM json_each(?))''', (json.dumps(list(entries)),))
    return len(entries)


def _notify(rows, resolved, changed: set[Path]) -> None:
    from registry.notifications import notify_changed

    for identity, integration, kind, external_id, path, owner in rows:
        if resolved.get(path) in changed:
            notify_changed({'id': identity, 'integration': integration, 'type': kind,
                            'external_id': external_id, 'parent_thread_id': owner})