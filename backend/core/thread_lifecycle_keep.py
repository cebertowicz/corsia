"""The one Keep answer both retention deleters act on (cebertowicz/corsia#4254).

A deleter never decides for itself whether an entry is kept. It asks here, once for
a whole batch of paths, and acts on three answers:

- ``KEPT`` — the reader says the entry is kept and its leave date is after ``now``.
- ``NOT_KEPT`` — not kept, kept but its leave date has come, or not a work-area
  entry cleanup can reach at all.
- ``UNKNOWN`` — the reader could not answer. This is a real answer, never read as
  ``NOT_KEPT``: an entry whose Keep period cannot be checked is left alone.

The periods, the 90 days and the rollout floor belong to the reader
(``registry.keep_state``); this module adds no number of its own and never raises
for a read that fails.

The repository inventory is not read. In the reader a registered repository only
turns an entry into a non-entry, which here means ``NOT_KEPT``: it can never spare
anything. So a deleter that only spares on this answer needs no inventory, and a
repository registration that cannot be read does not stop the cleanup.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime
from pathlib import Path

from registry import keep_state as reader
from registry.keep_areas import WorkAreas

#: The reader holds this entry: its Keep period has not ended.
KEPT = "kept"
#: Cleanup may remove this entry: nothing holds it, or its period has ended.
NOT_KEPT = "not_kept"
#: The reader could not answer, so nothing may be concluded from it.
UNKNOWN = "unknown"

#: Reads that fail leave the answer unknown rather than raising into a deleter.
_UNREADABLE = (sqlite3.Error, OSError, RuntimeError, ValueError)


def keep_verdicts(db, workspace: Path, now: datetime,
                  paths: list[Path]) -> dict[Path, str]:
    """Answer KEPT, NOT_KEPT or UNKNOWN for each path, reading the reader once.

    One ``WorkAreas`` for the batch, one ``entries_for``, one ``collect_marks`` and
    one rollout date, then the reader's own ``keep_state`` and ``leave_date`` per
    entry. Nothing is built at all for an empty list.
    """
    if not paths:
        return {}
    try:
        areas = WorkAreas(db, workspace=workspace, policies=[])
        if not areas.valid:
            return _unknown(paths)
        locations = areas.entries_for(list(paths))
        if not areas.valid:  # The ownership lookup failed on the way here.
            return _unknown(paths)
        marks = reader.collect_marks(db, list(locations.values()), areas=areas)
        rollout = _rollout(db)
    except _UNREADABLE:
        return _unknown(paths)

    # A path with no location is not a work-area entry, so cleanup may remove it.
    answers: dict[Path, str] = {path: NOT_KEPT for path in paths}
    for path, location in locations.items():
        entry = Path(path)
        try:
            state = reader.keep_state(
                path, db, now, areas=areas, location=location, marks=marks,
            )
            if state is None:  # The reader refuses the entry: not one of its own.
                continue
            leave, _shown = reader.leave_date(state, db, now, rollout=rollout)
            answers[entry] = KEPT if state["kept"] and leave > now else NOT_KEPT
        except _UNREADABLE:
            answers[entry] = UNKNOWN
    return answers


def _unknown(paths: list[Path]) -> dict[Path, str]:
    return {path: UNKNOWN for path in paths}


def _rollout(db) -> str:
    """The cleanup start date, read once for the batch, as the reader reads it."""
    row = db.execute(
        "SELECT rolled_out_at FROM file_cleanup_rollout WHERE singleton=1"
    ).fetchone()
    if row is None:
        raise RuntimeError("cleanup rollout date is missing")
    return row[0]