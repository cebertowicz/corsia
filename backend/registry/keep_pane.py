"""Project Keep answers into the Files pane without walking any folder."""

from datetime import datetime, timezone
import logging
from pathlib import Path

from registry.keep_areas import WorkAreas, is_purge_only
from registry.keep_facts import cached_states
from registry.keep_state import agent_of, collect_marks, first_wait, keep_state, leave_date
from registry.keep_walk import _entry_time, entry_estimate, folder_may_hide_marker

log = logging.getLogger(__name__)


def _row_times(resolved_paths: dict) -> dict:
    """Each row's own newest change: one lstat per row, never a walk."""
    times = {}
    for resolved in resolved_paths.values():
        try:
            times[resolved] = _entry_time(resolved.lstat())
        except OSError:
            continue
    return times


def _standing_answers(db, paths: list[Path]) -> dict:
    """The stored answers the cleanup stands behind now, by row.

    An agent can be started again after the night that stored its folders' answers.
    Its rows are then read as if nothing were stored, as they are after the next night.
    """
    states = cached_states(db, paths)
    if not states:
        return states
    wait = first_wait(db, [state['entry'] for state in states.values() if state is not None])
    return {path: state for path, state in states.items()
            if state is None or wait.covers(agent_of(state['entry']))}


def pane_keep_fields(db, resolved_paths: dict, now, *, policies=None, policy_invalid=False) -> dict:
    """Read each row's Keep answer for the Files list.

    A stored answer comes from the cleanup walk, for folders only. A row without one is estimated from
    its entry's own inode and the row's file, never walked and never stored, so the
    list costs a few lstats per row. An estimate can only be earlier than the walk's
    answer, so an estimated leave date that has already passed is not shown. An unkept
    folder may hold a nested marker the estimate cannot see, so it reads unknown.
    What goes only once its agent is purged has no leave date.
    """
    states = _standing_answers(db, list(resolved_paths.values()))
    stored = {state['entry'] for state in states.values() if state is not None}
    unknown = set()
    missing = [path for path, resolved in resolved_paths.items() if resolved not in states]
    if missing:
        areas = WorkAreas(db, policies=policies, policy_invalid=policy_invalid)
        locations = areas.entries_for(missing, resolved=resolved_paths)
        if not areas.valid:
            unknown.update(missing)
            missing = []
        marks = collect_marks(db, list(locations.values()), areas=areas) if areas.valid else {}
        per_entry = {}
        for path in missing:
            location = locations.get(path)
            state = None
            if location:
                entry = location[1]
                if entry not in per_entry:
                    try:
                        per_entry[entry] = keep_state(path, db, now, areas=areas, location=location, marks=marks,
                                                      facts={entry: entry_estimate(entry)})
                        # An unmarked folder may hold a nested marker the estimate cannot see.
                        if not per_entry[entry]['kept'] and folder_may_hide_marker(entry):
                            per_entry[entry] = None
                    except OSError as error:
                        log.warning('Keep read failed for %s: %r', entry, error)
                        per_entry[entry] = None
                state = per_entry[entry]
                if state is None:
                    unknown.add(path)
            states[resolved_paths[path]] = state
    wait = first_wait(db, [state['entry'] for state in states.values() if state is not None])
    row_times = _row_times(resolved_paths)
    newest_rows: dict[Path, float] = {}
    for resolved, state in states.items():
        if state is not None and resolved in row_times:
            entry = state['entry']
            newest_rows[entry] = max(newest_rows.get(entry, row_times[resolved]), row_times[resolved])
    entries: dict[Path, tuple] = {}
    # One answer per entry. A kept one goes first: an estimate reads a Keep the stored answer may predate.
    for state in sorted(filter(None, states.values()), key=lambda state: not state['kept']):
        entry = state['entry']
        if entry in entries:
            continue
        if entry in newest_rows:
            row_change = datetime.fromtimestamp(newest_rows[entry], timezone.utc)
            state = {**state, 'last_change': max(state['last_change'], row_change)}
        leave, show = leave_date(state, db, now, wait=wait)
        if is_purge_only(entry) or (entry not in stored and leave < now):
            show = False
        entries[entry] = (state['kept'], leave.isoformat() if show else None)
    result = {path: entries[state['entry']] for path, resolved in resolved_paths.items()
              if (state := states.get(resolved)) is not None}
    result.update({path: (None, None) for path in unknown})
    return result
