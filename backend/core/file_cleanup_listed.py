"""What earlier nights warned of: nothing leaves an agent's folder before its warning had time to be read.

Each night's record keeps the entries it listed as leaving, and when. A listing counts when
that night's notes were written, none of its warnings was withdrawn unread, and the entry is
still to leave at the very same instant: any change or Keep since moves that instant.

Approved file keep and cleanup design, project owner's decision 2026-12-01.
"""

from __future__ import annotations

from collections.abc import Mapping
from contextlib import closing
from datetime import date, datetime, time, timedelta
import json
from pathlib import Path
from typing import TYPE_CHECKING

from core.file_cleanup_state import (
    LEAVING_WINDOW, NIGHT_PREFIX, CleanupReport, Due, Listed, load_state, night_key, save_state,
)

if TYPE_CHECKING:
    from core.file_cleanup_judge import Entry

#: Nights, by date, with a warning withdrawn before it was read.
_WITHDRAWN = "withdrawn_nights"


def first_listings(db, leaving: Mapping[Path, datetime], today: date) -> dict[Path, date]:
    """The first night before ``today`` whose listing of each entry counts; an entry without one is left out."""
    waiting = {str(path): leaves for path, leaves in leaving.items()}
    first: dict[Path, date] = {}
    if not waiting:
        return first
    withdrawn = set(load_state(db).get(_WITHDRAWN, ()))
    # No night lists an entry sooner than this. The extra day covers any difference between time zones.
    since = min(leaving.values()).date() - LEAVING_WINDOW - timedelta(days=1)
    with closing(db.execute(
            "SELECT run_date,result_json FROM fact_extraction_runs WHERE run_date>=? AND run_date<? ORDER BY run_date",
            (night_key(since), night_key(today)))) as nights:
        for key, stored in nights:
            night, result = key.removeprefix(NIGHT_PREFIX), json.loads(stored or "{}")
            if night in withdrawn or not result.get("notes_written"):
                continue
            for items in result.get("leaving", {}).values():
                for path, (leaves, *_) in items.items():
                    if path in waiting and waiting[path] == datetime.fromisoformat(leaves):
                        first[Path(path)] = date.fromisoformat(night)
                        del waiting[path]
            if not waiting:
                break
    return first


def hold_unwarned(db, due: dict[Entry, Due], now: datetime, report: CleanupReport) -> None:
    """Take out of ``due`` what no night listed at least two nights ago, and list it tonight.

    Shared working folders have no agent to warn (FK6), so their entries are left in.
    """
    today = now.date()
    first = first_listings(db, warnings_of(due), today)
    for entry, found in list(due.items()):
        if entry.folder.owner is None:
            continue
        allowed = first.get(entry.path, today) + LEAVING_WINDOW
        if allowed <= today:
            continue
        del due[entry]
        # Its own date has passed, so the warning gives the first night that can take it.
        told = datetime.combine(allowed, time(12), now.tzinfo)
        report.leaving.setdefault(entry.folder.owner, []).append(
            Listed(entry.path, found.leaves, bool(found.facts.repository), told))


def warnings_of(due: Mapping[Entry, Due]) -> dict[Path, datetime]:
    """The date each due entry of an agent's folder must have been warned of."""
    return {entry.path: found.leaves for entry, found in due.items() if entry.folder.owner is not None}


def withdraw_listings(db, nights: set[str]) -> None:
    """Have no listing of these nights count: a warning they gave was withdrawn before it was read."""
    if nights:
        state = load_state(db)
        state[_WITHDRAWN] = sorted(nights.union(state.get(_WITHDRAWN, ())))
        save_state(db, state)
