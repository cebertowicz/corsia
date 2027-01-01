"""One Keep reader and leave-date calculation for a cleanup entry."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import json
import logging
from pathlib import Path
import sqlite3
from typing import NamedTuple

from registry.entry_index import EntryIndex
from registry.identity_bridge import OWNER_REGISTRATION_STATES
from registry.keep_areas import WorkAreas, entry_ancestors
from registry.keep_walk import entry_facts, folder_may_hide_marker
from registry.script_holds import SCRIPT, registered_scripts, script_marks
from registry.waiting_drafts import waiting_draft_marks, waiting_drafts

log = logging.getLogger(__name__)


def _date(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _mark_date(value: str | None) -> datetime | None:
    return _date(value) if value is not None else None


def _dated(marks: list[tuple[datetime | None, str]], now: datetime) -> list[tuple[datetime, str]]:
    """An undated mark holds for as long as its cause lasts, so it counts as made ``now``."""
    return [(at or now, source) for at, source in marks]


def _keep_rows(db, unique: list[tuple[Path, Path]], *, every: bool) -> list:
    """The Keep marks at, above or under these entries, or ``every`` mark there is."""
    if every:
        return db.execute('SELECT path,kept_at,source FROM file_keeps').fetchall()
    ancestors = sorted(frozenset().union(*(entry_ancestors(root, entry) for root, entry in unique)))
    ancestor_json = json.dumps(ancestors)
    entry_json = json.dumps([str(entry) for _, entry in unique])
    return db.execute(
        '''SELECT path,kept_at,source FROM file_keeps WHERE path IN (SELECT value FROM json_each(?))
           OR path IN (SELECT k.path FROM json_each(?) e JOIN file_keeps k
                       ON k.path>=e.value||'/' AND k.path<e.value||'0')''',
        (ancestor_json, entry_json),
    ).fetchall()


def collect_marks(db, locations: list[tuple[Path, Path]], *, areas: WorkAreas,
                  index: EntryIndex | None = None) -> dict[Path, list[tuple[datetime | None, str]]]:
    """Read marks, durable registrations, waiting drafts and registered scripts once per bounded batch of entries.

    A caller that compares other spellings, or reads again for the same entries, passes its ``index``.
    """
    unique = list(dict.fromkeys(locations))
    if not unique:
        return {}
    index = index or EntryIndex()
    keep_rows = _keep_rows(db, unique, every=index.respell is not None)
    states = ','.join('?' for _ in OWNER_REGISTRATION_STATES)
    registration_rows = db.execute(
        f"""SELECT i.path,r.created_at FROM artifact_identities i
            JOIN artifact_registrations r ON r.artifact_id=i.id
            WHERE i.state='active' AND i.retention='durable' AND r.retired_at IS NULL
              AND r.relationship_state IN ({states}) AND i.path IS NOT NULL
              AND i.path != '' AND instr(i.path, '://')=0""",
        OWNER_REGISTRATION_STATES,
    ).fetchall()
    records = [(row[0], row[1], row[2]) for row in keep_rows]
    records += [(row[0], row[1], 'registration') for row in registration_rows]
    records += _live_records(live_holds(db), areas, index)
    return _marks_by_entry(unique, records, areas, index)


@dataclass(frozen=True)
class LiveHolds:
    """What holds an entry without being counted by the Keep generation, as the database has it now."""

    drafts: list[dict]
    scripts: list[tuple[str, str | None]]


def live_holds(db) -> LiveHolds:
    return LiveHolds(waiting_drafts(db), registered_scripts(db))


def _live_records(holds: LiveHolds, areas: WorkAreas, index: EntryIndex) -> list[tuple[Path, str | None, str]]:
    return [*waiting_draft_marks(holds.drafts, areas.workspace, index.memo), *script_marks(holds.scripts, index.memo)]


def collect_live_marks(holds: LiveHolds, locations: list[tuple[Path, Path]], *, areas: WorkAreas,
                       index: EntryIndex) -> dict[Path, list[tuple[datetime | None, str]]]:
    """The live holds' part of ``collect_marks``, for a caller that holds the rest already."""
    return _marks_by_entry(list(dict.fromkeys(locations)), _live_records(holds, areas, index), areas, index)


def _marks_by_entry(unique: list[tuple[Path, Path]], marks: Sequence[tuple[str | Path, str | None, str]],
                    areas: WorkAreas, index: EntryIndex) -> dict[Path, list[tuple[datetime | None, str]]]:
    """The marks that hold each entry: at it, under it, or on a folder above it in its work area.

    A script's folder holds every entry below it, in whatever work area.
    """
    index.include(unique)
    asked = set(unique)
    result: dict[Path, list[tuple[datetime | None, str]]] = {entry: [] for _, entry in unique}
    working_roots = {root: areas.is_working_root(root) for root in dict.fromkeys(root for root, _ in unique)}
    for path, at, source in marks:
        registered = source == 'registration'
        for location in index.touched(path, follow=registered, beyond=source == SCRIPT):
            # Only a work-area root that is itself a working folder excludes its
            # registrations; a nested directory named working is ordinary content.
            if location in asked and not (registered and working_roots[location[0]]):
                result[location[1]].append((_mark_date(at), source))
    return result


def keep_state(path: str | Path, db, now: datetime, *, areas: WorkAreas | None = None,
               cache: dict | None = None, location: tuple[Path, Path] | None = None,
               marks: dict | None = None, facts: dict | None = None) -> dict | None:
    """Return entry facts and latest mark, or None for a path outside work areas."""
    areas = areas or WorkAreas(db)
    location = location or areas.entry_for(path)
    if location is None:
        return None
    root, entry = location
    if cache is not None and entry in cache:
        return cache[entry]
    walked = facts[entry] if facts is not None and entry in facts else entry_facts(entry)
    newest, marker = walked[:2]
    ancestors = entry_ancestors(root, entry) - {str(entry)}
    for parent_path in ancestors:
        parent = Path(parent_path)
        try:
            info = (parent / ".corsia-keep").lstat()
        except FileNotFoundError:
            continue
        from registry.keep_walk import _entry_time

        value = _entry_time(info)
        marker = max(marker or value, value)
    candidates: list[tuple[datetime, str]] = []
    if marker is not None:
        candidates.append((datetime.fromtimestamp(marker, timezone.utc), "migrated_marker"))
    if marks is None:
        marks = collect_marks(db, [location], areas=areas)
    candidates.extend(_dated(marks.get(entry, []), now))
    latest = max(candidates, default=None, key=lambda item: item[0])
    result = {"kept": latest is not None, "kept_at": latest[0] if latest else None,
              "source": latest[1] if latest else None, "last_change": datetime.fromtimestamp(newest, timezone.utc),
              "entry": entry}
    if cache is not None:
        cache[entry] = result
    return result


def needs_walk(estimated: dict) -> bool:
    """Whether only a walk can tell if this entry is kept, given its state read from ``entry_estimate``."""
    return not estimated["kept"] and folder_may_hide_marker(estimated["entry"])


def rollout_date(db) -> str:
    """The stored day cleanup started on this install; raises when it is missing."""
    row = db.execute("SELECT rolled_out_at FROM file_cleanup_rollout WHERE singleton=1").fetchone()
    if row is None:
        raise RuntimeError("cleanup rollout date is missing")
    return row[0]


def agent_of(path: Path) -> str | None:
    """The agent whose folder this is or holds this path, at its top or in a folder there."""
    return next((folder.name for folder in (path, *path.parents[:2]) if folder.parent.name == ".threads"), None)


class FirstWait(NamedTuple):
    """What the nightly cleanup covers, and how long that stays after its start whatever its age, as threads are now."""

    rollout: datetime
    helpers: datetime | None  # what finished helpers' files wait from; None before any start
    everything: bool  # the cleanup has started for every work area
    finished: frozenset[str]  # the finished helpers among the agents asked about

    def covers(self, agent: str | None) -> bool:
        """Whether the cleanup handles this agent's folder, or with None, the shared working folders."""
        return self.everything or (self.helpers is not None and agent in self.finished)

    def ends(self, entry: Path) -> datetime:
        # FK9 sets 14 days for every entry: a creation time can't show that one is new, because a save
        # can replace a file and an old file can be moved into a new folder. A finished helper's
        # entries wait 7: approved file keep and cleanup design, project owner's decision 2026-12-25.
        if self.helpers is not None and agent_of(entry) in self.finished:
            return self.helpers + timedelta(days=7)
        return self.rollout + timedelta(days=14)


def first_wait(db, entries: Iterable[Path] | None = None) -> FirstWait:
    """The first wait for a batch of entries, or for every finished helper's, reading threads once.

    Never stored: a helper that is started again has the longer wait again and is covered no
    more, and so is any agent whose thread is missing or can't be read. Raises without a
    readable rollout date, as ``keep_file`` then refuses.
    """
    from core.file_cleanup_state import read_starts
    from core.thread_lifecycle_workers import RETIRED_WORKER

    rollout, starts = _date(rollout_date(db)), read_starts(db)
    helpers = starts.helpers or (rollout if starts.everything else None)
    asked, agents = "", tuple[str, ...]()
    if entries is not None:
        named = {agent for entry in entries if (agent := agent_of(entry)) is not None}
        if not named:
            return FirstWait(rollout, helpers, starts.everything, frozenset())
        asked, agents = "id IN (SELECT value FROM json_each(?)) AND ", (json.dumps(sorted(named)),)
    try:
        finished = db.execute(f"SELECT id FROM threads WHERE {asked}{RETIRED_WORKER}", agents).fetchall()
    except sqlite3.Error as error:
        if entries is None:
            raise  # A night that can't tell whose files it covers has failed.
        log.warning("finished helpers could not be read: %s", type(error).__name__)
        finished = []
    return FirstWait(rollout, helpers, starts.everything, frozenset(row[0] for row in finished))


def leave_date(state: dict, db, now: datetime, *, wait: FirstWait | None = None) -> tuple[datetime, bool]:
    """Return the entry's leave instant and whether its pane date is visible.

    A caller with many entries reads their ``first_wait`` once and passes it.
    """
    # Approved file keep and cleanup design, project owner's decision 2026-12-01:
    # FK4 sets 90 days for kept entries; FK1 sets 7 days for unkept entries.
    if state["kept"]:
        leave = max(state["last_change"], state["kept_at"]) + timedelta(days=90)
    else:
        leave = state["last_change"] + timedelta(days=7)
    wait = wait or first_wait(db, [state["entry"]])
    leave = max(leave, wait.ends(state["entry"]))
    # FK5 sets the 14-day display window, under the same approved design and decision.
    return leave, not state["kept"] or leave <= now + timedelta(days=14)
