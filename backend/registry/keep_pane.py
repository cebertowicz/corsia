"""Project cached Keep answers into the Files pane."""

from registry.keep_areas import WorkAreas
from registry.keep_facts import cached_states
from registry.keep_state import collect_marks, keep_state, leave_date


def pane_keep_fields(db, resolved_paths: dict, now, *, policies=None, policy_invalid=False) -> dict:
    """Use warm answers and compute each missing entry once for this response."""
    states = cached_states(db, list(resolved_paths.values()))
    missing = [path for path, resolved in resolved_paths.items() if resolved not in states]
    if missing:
        areas = WorkAreas(db, policies=policies, policy_invalid=policy_invalid)
        locations = areas.entries_for(missing, resolved=resolved_paths)
        marks = collect_marks(db, list(locations.values()))
        per_entry = {}
        for path in missing:
            location = locations.get(path)
            state = None
            if location:
                entry = location[1]
                if entry not in per_entry:
                    try:
                        per_entry[entry] = keep_state(path, db, now, areas=areas, location=location, marks=marks)
                    except OSError:
                        per_entry[entry] = None
                state = per_entry[entry]
            states[resolved_paths[path]] = state
    rollout = db.execute('SELECT rolled_out_at FROM file_cleanup_rollout WHERE singleton=1').fetchone()
    if rollout is None:
        raise RuntimeError('cleanup rollout date is missing')
    entries = {}
    for state in states.values():
        if state is not None and state['entry'] not in entries:
            leave, show = leave_date(state, db, now, rollout=rollout[0])
            entries[state['entry']] = (state['kept'], leave.isoformat() if show else None)
    return {path: entries[state['entry']] for path, resolved in resolved_paths.items()
            if (state := states.get(resolved)) is not None}
