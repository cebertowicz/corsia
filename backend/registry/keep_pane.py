"""Project cached Keep answers into the Files pane."""

import logging

from registry.keep_areas import WorkAreas
from registry.keep_facts import cached_states
from registry.keep_state import collect_marks, keep_state, leave_date

log = logging.getLogger(__name__)


def pane_keep_fields(db, resolved_paths: dict, now, *, policies=None, policy_invalid=False, pending=None) -> dict:
    """Use warm answers and carry computed misses to the after-response writer."""
    states = cached_states(db, list(resolved_paths.values()))
    unknown = set()
    missing = [path for path, resolved in resolved_paths.items() if resolved not in states]
    if missing:
        generation = (db.execute('SELECT value FROM file_keep_generation WHERE singleton=1').fetchone()[0]
                      if pending is not None else None)
        areas = WorkAreas(db, policies=policies, policy_invalid=policy_invalid)
        locations = areas.entries_for(missing, resolved=resolved_paths)
        if not areas.valid:
            unknown.update(missing)
            missing = []
        marks = collect_marks(db, list(locations.values()), areas=areas) if areas.valid else {}
        per_entry = {}
        computed = {}
        for path in missing:
            location = locations.get(path)
            state = None
            if location:
                entry = location[1]
                if entry not in per_entry:
                    try:
                        per_entry[entry] = keep_state(path, db, now, areas=areas, location=location, marks=marks)
                    except OSError as error:
                        log.warning('Keep walk failed for %s: %r', entry, error)
                        per_entry[entry] = None
                state = per_entry[entry]
                if state is None:
                    unknown.add(path)
            canonical = resolved_paths[path]
            states[canonical] = state
            if location is None or state is not None:
                computed[canonical] = (location[1] if location else canonical, location[0] if location else None, state)
        if pending is not None and computed:
            pending.append((generation, computed, now))
    rollout = db.execute('SELECT rolled_out_at FROM file_cleanup_rollout WHERE singleton=1').fetchone()
    if rollout is None:
        raise RuntimeError('cleanup rollout date is missing')
    entries = {}
    for state in states.values():
        if state is not None and state['entry'] not in entries:
            leave, show = leave_date(state, db, now, rollout=rollout[0])
            entries[state['entry']] = (state['kept'], leave.isoformat() if show else None)
    result = {path: entries[state['entry']] for path, resolved in resolved_paths.items()
              if (state := states.get(resolved)) is not None}
    result.update({path: (None, None) for path in unknown})
    return result
