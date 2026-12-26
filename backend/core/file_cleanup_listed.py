"""What earlier nights warned of: nothing leaves an agent's folder before its warning had time to be read.

Each night's record keeps the entries it told an agent are leaving, and when. A listing counts from the
day that night's notes were written, which can be days after the night began, when the computer slept in
between. It counts only if one of those notes told an agent of the entry, that agent is still the one
to warn, none of the night's warnings was withdrawn unread, and the entry is still to leave at the
very same instant: any change or Keep since moves that instant. An entry nobody could be told of
stays, and is listed again each night.

Approved file keep and cleanup design, project owner's decisions 2026-12-01 and 2026-12-25.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from contextlib import closing
from datetime import date, datetime, time, timedelta
from functools import cache
import json
from pathlib import Path
from typing import TYPE_CHECKING

from loguru import logger

from core.file_cleanup_state import (
    LEAVING_WINDOW, NIGHT_PREFIX, CleanupReport, Due, Listed, failure_category, load_state, night_key, save_state,
)
from core.file_cleanup_warned import WarnedAgents
from tools.host_path_resolution import containment_key

if TYPE_CHECKING:
    from core.file_cleanup_judge import Entry

#: What ``warning_outcome`` counts, by its name in the night's health record.
WARNING_OUTCOME = ("warned", "warned_kept")
#: Nights, by date, with a warning withdrawn before it was read.
_WITHDRAWN = "withdrawn_nights"


def _told(result: dict) -> Iterator[tuple[str, tuple, str]]:
    """The entries a night listed and told an agent of: each with what its record keeps, and its agent's folder."""
    folders = result.get("readers", {}).keys()  # each agent's folder whose entries someone was told of
    for items in result.get("leaving", {}).values():
        for path, item in items.items():
            if folder := next((parent for parent in map(str, Path(path).parents) if parent in folders), None):
                yield path, item, folder


def told_only(result: dict) -> dict[str, dict[str, tuple]]:
    """What a night listed, less the entries no agent was told of: they are listed again each night, and can be many."""
    told = {path for path, *_ in _told(result)}
    return {owner: kept for owner, items in result.get("leaving", {}).items()
            if (kept := {path: item for path, item in items.items() if path in told})}


def first_listings(db, leaving: Mapping[Path, datetime], today: date) -> dict[Path, date]:
    """The first day before ``today`` that a listing of each entry counts from; an entry without one is left out.

    An agent that was told and has finished since may never have read it. Whoever is to be warned now
    then gets the two nights too.
    """
    waiting = {str(path): leaves for path, leaves in leaving.items()}
    first: dict[Path, date] = {}
    if not waiting:
        return first
    withdrawn = set(load_state(db).get(_WITHDRAWN, ()))
    agents = WarnedAgents(db)

    @cache
    def warned_now(folder: str) -> str | None:
        try:
            return agents.agent_for(Path(folder))
        except Exception as error:  # Unknown, so its entries stay and are listed again tonight.
            logger.warning("file cleanup could not tell which agent to warn: {}", failure_category(error))
            return None

    # No night lists an entry sooner than this. The extra day covers any difference between time zones.
    since = min(leaving.values()).date() - LEAVING_WINDOW - timedelta(days=1)
    with closing(db.execute(
            "SELECT run_date,result_json,ran_at FROM fact_extraction_runs WHERE run_date>=? AND run_date<? "
            "ORDER BY run_date", (night_key(since), night_key(today)))) as nights:
        for key, stored, ran_at in nights:
            result = json.loads(stored or "{}")
            if key.removeprefix(NIGHT_PREFIX) in withdrawn or not result.get("notes_written"):
                continue
            # Nothing saves a night after the write that marks its notes written.
            if (told_on := datetime.fromisoformat(ran_at).date()) >= today:
                continue
            for path, (leaves, *_), folder in _told(result):
                if (path in waiting and waiting[path] == datetime.fromisoformat(leaves)
                        and warned_now(folder) == result["readers"][folder]):
                    first[Path(path)] = told_on
                    del waiting[path]
            if not waiting:
                break
    return first


def hold_unwarned(db, due: dict[Entry, Due], now: datetime, report: CleanupReport) -> None:
    """Take out of ``due`` what no agent was told of at least two nights ago, and list it tonight.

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
            Listed(entry.path, found.leaves, told))


def warnings_of(due: Mapping[Entry, Due]) -> dict[Path, datetime]:
    """The date each due entry of an agent's folder must have been warned of."""
    return {entry.path: found.leaves for entry, found in due.items() if entry.folder.owner is not None}


def warning_outcome(db, today: date) -> dict[str, int]:
    """How many entries the last night before ``today`` warned an agent of, and how many got a Keep since.

    An entry is listed two nights running unless it is kept in between, so over many nights the
    first figure counts most twice.
    """
    counts = dict.fromkeys(WARNING_OUTCOME, 0)
    row = db.execute(
        "SELECT run_date,result_json,ran_at FROM fact_extraction_runs WHERE run_date>=? AND run_date<? "
        "ORDER BY run_date DESC LIMIT 1", (NIGHT_PREFIX, night_key(today))).fetchone()
    if row is None:
        return counts
    result = json.loads(row[1] or "{}")
    if not result.get("notes_written") or row[0].removeprefix(NIGHT_PREFIX) in load_state(db).get(_WITHDRAWN, ()):
        return counts
    keeps = {containment_key(Path(kept)) for (kept,) in db.execute(
        "SELECT path FROM file_keeps WHERE julianday(kept_at)>julianday(?)", (row[2],))}
    # A Keep holds the entry it is on, the one it is inside, and every one below it.
    around = keeps.union(*(map(str, Path(kept).parents) for kept in keeps))
    for name, _item, _folder in _told(result):
        key = containment_key(Path(name))
        kept = key in around or not keeps.isdisjoint(map(str, Path(key).parents))
        counts["warned"] += 1
        counts["warned_kept"] += kept
    return counts


def withdraw_listings(db, nights: set[str]) -> None:
    """Have no listing of these nights count: a warning they gave was withdrawn before it was read."""
    if nights:
        state = load_state(db)
        state[_WITHDRAWN] = sorted(nights.union(state.get(_WITHDRAWN, ())))
        save_state(db, state)
