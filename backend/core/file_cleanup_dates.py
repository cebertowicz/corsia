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
from registry.keep_state import agent_of, collect_marks, first_wait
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
    """Whether a stored path names one of the finished helpers' own folders.

    One lookup per agent folder the path names, so the cost doesn't grow with the number of helpers.
    """
    return any(rest.partition('/')[0] in finished for rest in path.split('/.threads/')[1:])


def refresh(db, rows: Sequence, now: datetime | None = None, *, everything: bool = False) -> DatesFill:
    """Walk every selected registration's entry and store the facts.

    The walk happens first and alone, so a busy install's registrations do not
    throw it away; each attempt then reads the Keep generation counter and,
    only after it, everything the night decides with -- what it covers, the
    work areas, the placements, what it leaves alone and the marks -- and
    writes if the counter still holds. A registration or a Keep that lands
    during the walk is therefore read before the write, and a change of the
    counter repeats only the part after the walk, up to ``_ATTEMPTS`` times in
    all. ``rows`` are registration rows as ``covered_registrations`` returns
    them. ``everything`` stands in for the coverage when the cleanup covers
    every agent's folders; the nightly fill leaves it out, and the placements
    then apply the night's own coverage, so no caller can store an answer for
    a folder the night does not cover.
    """
    from registry.keep_state import keep_state  # Read at call time, as the night's readers are.

    now = now or datetime.now(timezone.utc)
    paths = list(dict.fromkeys(row[4] for row in rows if row[4] and '://' not in row[4]))
    memo: dict[Path, Path] = {}
    resolved = {path: resolve_with_memo(path, memo) for path in paths}
    previous = cached_states(db, list(resolved.values()))
    placements = _placements(db, paths, resolved, everything)
    if placements is None:
        return DatesFill('failed', 0, 0)
    _, locations, _ = placements
    with background_disk_io():  # The walk is the fill's disk work; its writes ride at normal priority.
        walked, failed = _walk({location[1] for location in locations.values()})
    return _store(db, rows, paths, resolved, walked, previous, keep_state, now, failed, everything)


def _placements(db, paths: list[str], resolved: dict[str, Path], everything: bool):
    """The work areas, each path's placement, and the paths the night does not cover.

    Coverage is the night's own -- ``FirstWait.covers`` on each entry's agent --
    applied here rather than left to callers, so no caller can store an answer
    for a folder the night does not cover; ``everything`` stands in for it when
    a test fills agents the cleanup does not cover. None when the work areas
    cannot be read: the night decides nothing then, and nothing is written.
    """
    areas = WorkAreas(db)
    locations = areas.entries_for(paths, resolved=resolved)
    if not areas.valid:  # Asked after the placements too: reading what the person owns can fail in there.
        return None
    if everything:
        return areas, locations, frozenset()
    wait = first_wait(db)
    dropped = {path for path, location in locations.items() if not wait.covers(agent_of(location[1]))}
    return areas, {path: location for path, location in locations.items() if path not in dropped}, dropped


def _walk(entries: Iterable[Path]) -> tuple[dict[Path, EntryFacts], set[Path]]:
    """Every entry's filesystem facts, walked before anything reads the counter.

    A gone entry is skipped as quietly as the night skips it: no answer, no
    warning, no count. One whose walk fails for any other reason gets no
    answer, its stored one goes, and it counts as unread.
    """
    walked: dict[Path, EntryFacts] = {}
    failed: set[Path] = set()
    for entry in entries:
        try:
            walked[entry] = entry_facts(entry)
        except FileNotFoundError:
            continue  # gone: there is nothing to read, nothing to store, nothing to count
        except OSError as error:
            log.warning('Keep walk failed for %s: %r', entry, error)
            failed.add(entry)
    return walked, failed


def _left_alone(areas: WorkAreas, locations: Mapping[str, tuple[Path, Path]],
                walked: Mapping[Path, EntryFacts], failed: set[Path]) -> set[Path]:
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
        except FileNotFoundError:
            continue  # gone since the walk: no answer, no count
        except OSError as error:
            log.warning('Keep read failed for %s: %r', entry, error)
            failed.add(entry)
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


def _store(db, rows, paths, resolved, walked, previous, keep_state,
           now: datetime, failed: set[Path], everything: bool) -> DatesFill:
    """Work out the answers from the walked facts and store them, once the counter holds still.

    Each attempt reads the counter first and the night's decisions only after
    it -- the placements, what it leaves alone and the marks -- so a change
    that landed during the walk is read before the write; only the part after
    the walk is repeated.
    """
    stamp = now.isoformat()
    for _ in range(_ATTEMPTS):
        generation = db.execute('SELECT value FROM file_keep_generation WHERE singleton=1').fetchone()[0]
        placements = _placements(db, paths, resolved, everything)
        if placements is None:
            return DatesFill('failed', 0, len(failed))  # the work areas cannot be read: write nothing
        areas, locations, dropped = placements
        alone = _left_alone(areas, locations, walked, failed)
        marks = collect_marks(db, list(locations.values()), areas=areas)
        states = _states(db, locations, walked, alone, marks, areas, keep_state, now, failed)
        values = _values(resolved, locations, states, dropped)
        with write_transaction(db, scope='refresh_keep_entry_facts') as connection:
            if connection.execute('SELECT value FROM file_keep_generation WHERE singleton=1').fetchone()[0] != generation:
                continue  # The registry moved while the answers were worked out; read it again.
            stored = _write(connection, values, stamp)
        changed = {path for path, (_, _, state) in values.items() if previous.get(path) != state}
        if changed:
            _notify(rows, resolved, changed)
        return DatesFill('ok', stored, len(failed))
    return DatesFill('changed_meanwhile', 0, len(failed))


def _states(db, locations, walked, alone, marks, areas, keep_state, now: datetime,
            failed: set[Path]) -> dict[Path, dict]:
    """Each stored entry's answer, worked out from the walked facts.

    A gone entry gets no answer; one whose read fails gets none too and counts
    as unread, each entry once however many attempts repeat it.
    """
    states: dict[Path, dict] = {}
    for path, location in locations.items():
        entry = location[1]
        if entry in states or entry in alone or entry not in walked:
            continue
        try:
            states[entry] = keep_state(path, db, now, areas=areas, location=location, marks=marks,
                                       facts={entry: walked[entry]})
        except FileNotFoundError:
            continue  # gone since the walk: no answer, no count
        except OSError as error:
            log.warning('Keep read failed for %s: %r', entry, error)
            failed.add(entry)
    return states


def _values(resolved, locations, states, dropped: frozenset[str]) -> dict[Path, tuple[Path, Path | None, dict | None]]:
    """Each resolved path's row: its entry, the entry's root, and its answer.

    A path the night does not cover gets no row at all, so its list shows it no
    date; a path in no work area gets one that holds no answer, standing over
    any stored one.
    """
    values: dict[Path, tuple[Path, Path | None, dict | None]] = {}
    for path, canonical in resolved.items():
        if path in dropped:
            continue
        location = locations.get(path)
        if location is None:
            values[canonical] = (canonical, None, None)
        elif (state := states.get(location[1])) is not None:
            values[canonical] = (location[1], location[0], state)
    return values


def _write(connection, values, stamp: str) -> int:
    """Store the answers, and drop every stored one this fill does not stand behind.

    The count is of the entries stored with an answer; a row that holds none is
    not one.
    """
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
    return len({entry for entry, _, state in values.values() if state is not None})


def _notify(rows, resolved, changed: set[Path]) -> None:
    from registry.notifications import notify_changed

    for identity, integration, kind, external_id, path, owner in rows:
        if resolved.get(path) in changed:
            notify_changed({'id': identity, 'integration': integration, 'type': kind,
                            'external_id': external_id, 'parent_thread_id': owner})