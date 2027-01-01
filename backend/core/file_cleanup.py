"""One run of the nightly file cleanup: settle what a stop left, find what is due, remove it.

Approved file keep and cleanup design, project owner's decision 2026-12-01:
- FK1: an entry that isn't kept leaves whole 7 days after anything in it last
  changed, in active, mid-turn and finished agents alike.
- FK4: a kept entry leaves 90 days after its last change or last keep.
- FK7: each removal has one Deleted record, whole folders included.
- FK9: nothing leaves before the first wait after the start is over.
- Nothing leaves an agent's folder unless a night at least two nights earlier warned of it.
- An entry that is itself a link stays, wherever it leads: ``keep_file`` answers for what a link
  leads to, so nobody could keep the link. One inside a folder goes with the folder.
- Until the cleanup starts for everything, a night covers finished helpers' own folders alone
  (project owner's decision 2026-12-25). ``registry.keep_state.first_wait`` says which those are,
  here and again under the lock that records a removal.

``core.file_cleanup_judge`` says what may leave and when; ``core.file_cleanup_remove``
removes one entry. Nothing is removed until the cleanup is activated, and a run
never activates it.
"""

from __future__ import annotations

from datetime import datetime

from loguru import logger

from core.file_cleanup_judge import Entry, Standing, list_entries, spelled_index
from core.file_cleanup_listed import hold_unwarned, warnings_of
from core.file_cleanup_registry import Registry
from core.file_cleanup_remove import remove_entry, settle_held
from core.file_cleanup_state import (
    INVENTORY, LEAVING_WINDOW, NOT_ACTIVATED, CleanupReport, Due, Listed, failure_category, is_activated,
)
from infra.darwin_resource_policy import background_disk_io
from infra.database import TransactionOwnershipError
from registry.holding import has_holding_prefix
from registry.keep_areas import WorkAreas
from registry.keep_state import FirstWait, agent_of, first_wait
from registry.keep_walk import entry_facts


def run_cleanup(db, *, now: datetime | None = None, report: CleanupReport | None = None) -> CleanupReport:
    """Run once on a clean connection, accumulating findings even if a later step fails."""
    if db.in_transaction:
        raise TransactionOwnershipError("the file cleanup requires a clean connection")
    now = now or datetime.now().astimezone()  # Nights are counted by this computer's own dates.
    report = settle_held(db, report, now=now)
    if not is_activated(db):
        report.stopped = NOT_ACTIVATED
        return report
    if report.stopped is not None:
        return report
    areas = WorkAreas(db)
    wait = first_wait(db)
    entries, standing = judged_entries(db, areas, wait, report)
    if not areas.valid:
        report.stopped = INVENTORY
        return report
    report.entries = len(entries)
    with background_disk_io():
        due = _due(areas, entries, standing, now, wait, report)
    hold_unwarned(db, due, now, report)
    registry = Registry(db, {entry: found.facts for entry, found in due.items()}, now, warnings_of(due))
    for entry in due:
        try:
            remove_entry(db, registry, entry, now, report)
        except OSError as error:  # Its work area can no longer be opened.
            logger.warning("file cleanup could not reach an entry: {}", failure_category(error))
            report.unread.append(entry.path)
    return report


def judged_entries(db, areas: WorkAreas, wait: FirstWait, report: CleanupReport) -> tuple[list[Entry], Standing]:
    """The entries the cleanup may remove once their time is up, and the standing that says so.

    None when ``areas`` is not valid, which the caller must check: reading the standing can find that out.
    """
    with background_disk_io():
        listed = list_entries(areas, report, wait) if areas.valid else []
    entries = [entry for entry in listed if not entry.is_link]
    standing = Standing(db, areas, entries, spelled_index(entries))
    return ([entry for entry in entries if standing.allows(entry)] if areas.valid else [], standing)


def forget_uncovered(db, report: CleanupReport) -> None:
    """Leave out of ``report.unread`` the work areas a night does not cover; settling looks into every one.

    What is in a holding folder stays in: the cleanup put it there.
    """
    try:
        wait = first_wait(db)
    except Exception as error:  # Nobody can tell, so everything is told.
        logger.warning("file cleanup could not read what it covers: {}", failure_category(error))
        return
    report.unread = [path for path in report.unread if path.name == ".threads" or has_holding_prefix(path.name)
                     or wait.covers(agent_of(path))]


def _held_by_a_script(entry: Entry, standing: Standing, now: datetime, wait: FirstWait) -> bool:
    """For the night's health record alone, so an entry that can't be read is only left out of the count."""
    try:
        return standing.only_a_script_holds(entry, now, wait)
    except OSError:
        return False


def repository_held(entry, facts) -> bool:
    """FK11: a repository's own remover checks for unsaved work."""
    return facts.repository or entry.in_repository


def _due(areas: WorkAreas, entries: list[Entry], standing: Standing, now: datetime, wait: FirstWait,
         report: CleanupReport) -> dict[Entry, Due]:
    """The entries due by ``now``, each with the facts it was walked with and its date.

    An agent's own entries that leave soon after go in ``report.leaving``.
    """
    due = {}
    horizon = now + LEAVING_WINDOW
    for entry in entries:
        if not standing.may_leave_by(entry, horizon):
            report.script_held += _held_by_a_script(entry, standing, now, wait)
            continue
        report.walked += 1
        try:
            facts = entry_facts(entry.path)
            if areas.may_be_unlisted_copy(entry.path, facts):
                continue
            leaves = standing.leaves(entry, facts, now, wait)
        except FileNotFoundError:
            continue  # Gone, or changing right now: the next run judges it.
        except OSError as error:
            logger.warning("file cleanup could not read an entry: {}", failure_category(error))
            report.unread.append(entry.path)
            continue
        if repository_held(entry, facts):
            report.repository_held += leaves <= now
        elif leaves <= now:
            due[entry] = Due(facts, leaves)
        elif leaves <= horizon and entry.folder.owner is not None:
            report.leaving.setdefault(entry.folder.owner, []).append(Listed(entry.path, leaves, told=leaves))
    return due
