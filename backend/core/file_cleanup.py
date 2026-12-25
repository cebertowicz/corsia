"""One run of the nightly file cleanup: settle what a stop left, find what is due, remove it.

Approved file keep and cleanup design, project owner's decision 2026-12-01:
- FK1: an entry that isn't kept leaves whole 7 days after anything in it last
  changed, in active, mid-turn and finished agents alike.
- FK4: a kept entry leaves 90 days after its last change or last keep.
- FK7: each removal has one Deleted record, whole folders included.
- FK9: nothing leaves before the rollout floor.

``core.file_cleanup_judge`` says what may leave and when; ``core.file_cleanup_remove``
removes one entry. Nothing is removed until the cleanup is activated, and a run
never activates it.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from loguru import logger

from core.file_cleanup_judge import Entry, Standing, list_entries, spelled_index
from core.file_cleanup_registry import Registry
from core.file_cleanup_remove import remove_entry, settle_held
from core.file_cleanup_state import INVENTORY, NOT_ACTIVATED, CleanupReport, failure_category, is_activated
from infra.darwin_resource_policy import background_disk_io
from infra.database import TransactionOwnershipError
from registry.keep_areas import WorkAreas
from registry.keep_state import rollout_date
from registry.keep_walk import EntryFacts, entry_facts

#: FK6: approved design, project owner's decision 2026-12-01.
LEAVING_WINDOW = timedelta(days=2)


def run_cleanup(db, *, now: datetime | None = None, report: CleanupReport | None = None) -> CleanupReport:
    """Run once on a clean connection, accumulating findings even if a later step fails."""
    if db.in_transaction:
        raise TransactionOwnershipError("the file cleanup requires a clean connection")
    now = now or datetime.now(timezone.utc)
    report = settle_held(db, report, now=now)
    if not is_activated(db):
        report.stopped = NOT_ACTIVATED
        return report
    if report.stopped is not None:
        return report
    areas = WorkAreas(db)
    with background_disk_io():
        entries = list_entries(areas, report) if areas.valid else []
    standing = Standing(db, areas, entries, spelled_index(entries))
    if not areas.valid:
        report.stopped = INVENTORY
        return report
    entries = [entry for entry in entries if standing.allows(entry)]
    report.entries = len(entries)
    rollout = rollout_date(db)
    with background_disk_io():
        due = _due(entries, standing, now, rollout, report)
    registry = Registry(db, due, now)
    for entry in due:
        try:
            remove_entry(db, registry, entry, now, rollout, report)
        except OSError as error:  # Its work area can no longer be opened.
            logger.warning("file cleanup could not reach an entry: {}", failure_category(error))
            report.unread.append(entry.path)
    return report


def _held_by_a_script(entry: Entry, standing: Standing, now: datetime, rollout: str) -> bool:
    """For the night's health record alone, so an entry that can't be read is only left out of the count."""
    try:
        return standing.only_a_script_holds(entry, now, rollout)
    except OSError:
        return False


def _due(entries: list[Entry], standing: Standing, now: datetime, rollout: str,
         report: CleanupReport) -> dict[Entry, EntryFacts]:
    """The entries due by ``now``, each with the facts it was walked with.

    An agent's own entries that leave soon after go in ``report.leaving``.
    """
    due = {}
    horizon = now + LEAVING_WINDOW
    for entry in entries:
        if not standing.may_leave_by(entry, horizon):
            report.script_held += _held_by_a_script(entry, standing, now, rollout)
            continue
        report.walked += 1
        try:
            facts = entry_facts(entry.path)
            leaves = standing.leaves(entry, facts, now, rollout)
        except FileNotFoundError:
            continue  # Gone, or changing right now: the next run judges it.
        except OSError as error:
            logger.warning("file cleanup could not read an entry: {}", failure_category(error))
            report.unread.append(entry.path)
            continue
        if leaves <= now:
            due[entry] = facts
        elif leaves <= horizon and entry.folder.owner is not None:
            report.leaving.setdefault(entry.folder.owner, []).append((entry.path, leaves))
    return due
