"""Project Keep answers into the Files pane without walking any folder."""

from datetime import datetime, timezone
import logging
from pathlib import Path

from registry.keep_areas import WorkAreas, is_purge_only
from registry.keep_facts import cached_states
from registry.keep_state import agent_of, collect_marks, first_wait, keep_state, leave_date, needs_walk
from registry.keep_walk import _entry_time, entry_estimate

log = logging.getLogger(__name__)


def _row_times(resolved_paths: dict) -> dict:
    """Each row's own newest change: one lstat per row, never a walk."""
    times = {}
    for path, resolved in resolved_paths.items():
        try:
            times[path] = _entry_time(resolved.lstat())
        except OSError:
            continue
    return times


def _live_answers(db, areas: WorkAreas, locations: dict, now) -> tuple[dict[Path, dict | None], set[Path]]:
    """Each entry's Keep answer from its own inode, None when unreadable, and the folders only a walk can judge."""
    marks = collect_marks(db, list(locations.values()), areas=areas)
    answers: dict[Path, dict | None] = {}
    unjudged = set()
    for path, location in locations.items():
        entry = location[1]
        if entry in answers:
            continue
        try:
            state = keep_state(path, db, now, areas=areas, location=location, marks=marks,
                               facts={entry: entry_estimate(entry)})
            if needs_walk(state):
                unjudged.add(entry)
            answers[entry] = state
        except OSError as error:
            log.warning('Keep read failed for %s: %r', entry, error)
            answers[entry] = None
    return answers, unjudged


def _walked_answer(live: dict, stored: dict | None) -> dict | None:
    """What the night's walk says of a folder the list can't judge, or None for unknown.

    A Keep found deeper in the folder no longer stands once the folder itself has changed:
    another folder may have taken its place.
    """
    if stored is None or (stored['kept'] and live['last_change'] > stored['last_change']):
        return None
    return {**stored, 'last_change': max(stored['last_change'], live['last_change'])}


def pane_keep_fields(db, resolved_paths: dict, now, *, policies=None, policy_invalid=False) -> dict:
    """Read each row's Keep answer for the Files list.

    Every row is estimated from its entry's own inode and the row's file, never walked and
    never stored, so the list costs a few lstats per row. An estimate can only be earlier than
    the walk's answer, so an estimated leave date that has already passed is not shown. An unkept
    folder may hold a nested marker the estimate cannot see: it reads what the last night's walk
    stored, while the cleanup still covers its agent, and unknown otherwise.
    What goes only once its agent is purged has no leave date.
    """
    areas = WorkAreas(db, policies=policies, policy_invalid=policy_invalid)
    locations = areas.entries_for(list(resolved_paths), resolved=resolved_paths)
    if not areas.valid:
        return {path: (None, None) for path in resolved_paths}
    states, unjudged = _live_answers(db, areas, locations, now)
    wait = first_wait(db, [entry for entry, state in states.items() if state is not None])
    # An agent can be started again after the night that stored its folders' answers.
    stored = cached_states(db, [entry for entry in unjudged if wait.covers(agent_of(entry))])
    states.update({entry: _walked_answer(states[entry], stored.get(entry)) for entry in unjudged})
    newest_rows: dict[Path, float] = {}
    for path, time in _row_times(resolved_paths).items():
        if path in locations:
            entry = locations[path][1]
            newest_rows[entry] = max(newest_rows.get(entry, time), time)
    entries: dict[Path, tuple] = {}
    for entry, state in states.items():
        if state is None:
            entries[entry] = (None, None)
            continue
        if entry in newest_rows:
            row_change = datetime.fromtimestamp(newest_rows[entry], timezone.utc)
            state = {**state, 'last_change': max(state['last_change'], row_change)}
        leave, show = leave_date(state, db, now, wait=wait)
        if is_purge_only(entry) or (entry not in unjudged and leave < now):
            show = False
        entries[entry] = (state['kept'], leave.isoformat() if show else None)
    return {path: entries[location[1]] for path, location in locations.items()}
