"""Remove ``ask_places`` rows that have been orphans for 30 days (the design's handoff item L10).

Runs once a day inside the nightly retention run (``core.thread_lifecycle_trims.run_trims``); the
Activity read stays read-only. For each person with stored rows it takes every key Activity lists
from the caller's ``list_keys`` (the nightly run passes a full unscoped Activity read: every kind,
no project filter, ``core.thread_lifecycle_ask_places.activity_keys``), so this module never
imports the API layer, and finds the orphans:

- a stored key that Activity no longer lists: its ask left without its source calling ``end()``
  (a fill approval dropped on restart, a deleted reply, a released document, lost access, a
  decision edited back to draft), or its key changed at source;
- a per-document row written for an earlier instance of its document's ask, which every read
  already counts as no row.

A newly found orphan is marked with ``orphan_since``; a row that is no longer one is unmarked; a
row marked 30 days or more is removed. Every place write clears the mark (``ask_place._save``),
and a removal re-checks inside its write: the mark must be unchanged since the read, and the
row's own source must not show its ask open on the row's instance. A removed row records no exit
event, because its ask's exit was never seen.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Callable, NamedTuple

from loguru import logger

from plans.ask_place import PER_DOCUMENT
from plans.ask_place_sources import probe, read_asks, split_key

#: How long a row stays an orphan before it is removed (L10, agreed with the store's owner).
ORPHAN_DAYS = 30

# A mark lands only on the row as read: a place write in between changes one of these.
_AS_READ = " AND person_set_at IS ? AND lead_set_at IS ? AND asker_set_at IS ? AND ask_instance IS ?"

#: Every key Activity lists for one person, tasks and notifications: ``list_keys(db, user_id)``.
ListKeys = Callable[[Any, str], set[str]]


class OrphanPass(NamedTuple):
    """What one pass did: rows removed, and people whose part of the pass failed."""

    removed: int
    errors: int


def remove_orphans(db, list_keys: ListKeys, *, now: datetime | None = None) -> OrphanPass:
    """One pass over every person with stored rows.

    One person's failure is logged, counted in ``errors``, and the pass goes on to the next.
    """
    now = now or datetime.now(timezone.utc)
    removed = errors = 0
    for (user_id,) in db.execute("SELECT DISTINCT user_id FROM ask_places").fetchall():
        try:
            removed += _sweep_person(db, str(user_id), now, list_keys)
        except Exception:  # noqa: BLE001 - one person's read must not stop the others
            errors += 1
            logger.exception("ask places: orphan pass failed for one person; the others go on")
    return OrphanPass(removed, errors)


def orphans(db, user_id: str, stored: dict[str, dict[str, Any]], listed: set[str]) -> set[str]:
    """The stored keys that are orphans against this full list of Activity's keys."""
    current = read_asks(db, user_id, [key for key in stored if key in listed and split_key(key)[0] in PER_DOCUMENT])
    return {
        key for key, row in stored.items()
        if key not in listed
        or (key in current and row.get("ask_instance") != current[key].instance)
    }


def _sweep_person(db, user_id: str, now: datetime, list_keys: ListKeys) -> int:
    from infra.database import write_transaction

    listed = list_keys(db, user_id)
    stored = {str(r["ask_key"]): dict(r) for r in db.execute("SELECT * FROM ask_places WHERE user_id=?", (user_id,))}
    found = orphans(db, user_id, stored, listed)
    cutoff = now - timedelta(days=ORPHAN_DAYS)
    unmark = [key for key, row in stored.items() if key not in found and row.get("orphan_since")]
    mark = [stored[key] for key in found if not stored[key].get("orphan_since")]
    due = [stored[key] for key in found if (since := _since(stored[key])) is not None and since <= cutoff]
    if not (unmark or mark or due):
        return 0
    removed = kept_live = 0
    with write_transaction(db, scope="ask_places_orphans") as tx:
        for key in unmark:
            tx.execute("UPDATE ask_places SET orphan_since=NULL WHERE user_id=? AND ask_key=?", (user_id, key))
        for row in mark:
            tx.execute(
                "UPDATE ask_places SET orphan_since=? WHERE user_id=? AND ask_key=? AND orphan_since IS NULL" + _AS_READ,
                (now.isoformat(), user_id, row["ask_key"], *_read_marks(row)),
            )
        for row in due:
            if _live(tx, user_id, row):
                kept_live += 1
                continue
            removed += tx.execute(
                "DELETE FROM ask_places WHERE user_id=? AND ask_key=? AND orphan_since=?",
                (user_id, row["ask_key"], row["orphan_since"]),
            ).rowcount
    logger.info("ask places: orphan pass marked={} unmarked={} removed={} kept_live={}",
                len(mark), len(unmark), removed, kept_live)
    return removed


def _since(row: dict[str, Any]) -> datetime | None:
    value = row.get("orphan_since")
    if not value:
        return None
    instant = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    return instant if instant.tzinfo else instant.replace(tzinfo=timezone.utc)


def _read_marks(row: dict[str, Any]) -> tuple:
    return row["person_set_at"], row["lead_set_at"], row["asker_set_at"], row["ask_instance"]


def _live(db, user_id: str, row: dict[str, Any]) -> bool:
    """Whether the row's own source still shows its ask open, on the row's instance when it has one."""
    ask = probe(db, user_id, str(row["ask_key"]))
    if not ask.open:
        return False
    return split_key(str(row["ask_key"]))[0] not in PER_DOCUMENT or ask.instance == row.get("ask_instance")
