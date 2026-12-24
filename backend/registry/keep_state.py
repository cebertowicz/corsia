"""One Keep reader and leave-date calculation for a cleanup entry."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path

from infra.path_resolve import resolve_with_memo
from registry.identity_bridge import OWNER_REGISTRATION_STATES
from registry.keep_areas import WorkAreas, entry_ancestors
from registry.keep_walk import entry_facts
from registry.waiting_drafts import waiting_draft_marks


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


def _spelled_marks(records: list[tuple], memo: dict[Path, Path],
                   respell: Callable[[Path], Path] | None) -> list[tuple[Path, str | None, str]]:
    """Each mark with the path to look it up by: a registration's is where it leads."""
    if respell is None:
        return [(resolve_with_memo(path, memo) if source == 'registration' else Path(path), at, source)
                for path, at, source in records]
    # A registration as registered too: a link that is itself the entry resolves away.
    return [(respell(Path(path)), at, source) for path, at, source in records] + [
        (respell(resolve_with_memo(path, memo)), at, source)
        for path, at, source in records if source == 'registration']


def collect_marks(db, locations: list[tuple[Path, Path]], *, areas: WorkAreas,
                  respell: Callable[[Path], Path] | None = None,
                  ) -> dict[Path, list[tuple[datetime | None, str]]]:
    """Read marks, durable registrations and waiting drafts once per bounded batch of entries.

    ``respell`` rewrites a mark's path in an entry's own spelling
    (``registry.path_spelling``); without it, paths are compared as written.
    """
    unique = list(dict.fromkeys(locations))
    result: dict[Path, list[tuple[datetime | None, str]]] = {entry: [] for _, entry in unique}
    if not unique:
        return result
    keep_rows = _keep_rows(db, unique, every=respell is not None)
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
    memo: dict[Path, Path] = {}
    records += waiting_draft_marks(db, areas.workspace, memo)
    # Look each mark up in two maps instead of testing it against every entry: the
    # entries a mark is at or under, and the entries it is a folder-level mark above.
    by_entry: dict[Path, list[tuple[Path, Path]]] = {}
    above: dict[Path, list[tuple[Path, Path]]] = {}
    working_roots: dict[Path, bool] = {}
    for pair in unique:
        root, entry = pair
        by_entry.setdefault(entry, []).append(pair)
        if root not in working_roots:
            working_roots[root] = areas.is_working_root(root)
        for ancestor in entry.parents:
            above.setdefault(ancestor, []).append(pair)
            if ancestor == root:
                break
    for mark, at, source in _spelled_marks(records, memo, respell):
        matched: dict[tuple[Path, Path], None] = {}
        for candidate in (mark, *mark.parents):
            for pair in by_entry.get(candidate, ()):
                matched[pair] = None
        for pair in above.get(mark, ()):
            root = pair[0]
            if mark == root or root in mark.parents:
                matched[pair] = None
        for root, entry in matched:
            # Only a work-area root that is itself a working folder excludes its
            # registrations; a nested directory named working is ordinary content.
            if source == 'registration' and working_roots[root] and (mark == root or root in mark.parents):
                continue
            result[entry].append((_mark_date(at), source))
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
    newest, marker = facts[entry] if facts is not None and entry in facts else entry_facts(entry)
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


def rollout_date(db) -> str:
    """The stored day cleanup started on this install; raises when it is missing."""
    row = db.execute("SELECT rolled_out_at FROM file_cleanup_rollout WHERE singleton=1").fetchone()
    if row is None:
        raise RuntimeError("cleanup rollout date is missing")
    return row[0]


def leave_date(state: dict, db, now: datetime, *, rollout: str | None = None) -> tuple[datetime, bool]:
    """Return the entry's leave instant and whether its pane date is visible."""
    # Approved file keep and cleanup design, project owner's decision 2026-12-01:
    # FK4 sets 90 days for kept entries; FK1 sets 7 days for unkept entries.
    if state["kept"]:
        leave = max(state["last_change"], state["kept_at"]) + timedelta(days=90)
    else:
        leave = state["last_change"] + timedelta(days=7)
    if rollout is None:
        rollout = rollout_date(db)
    # FK9 sets the 14-day rollout floor; FK5 sets the 14-day display window,
    # under the same approved design and project owner's decision above.
    leave = max(leave, _date(rollout) + timedelta(days=14))
    return leave, not state["kept"] or leave <= now + timedelta(days=14)
