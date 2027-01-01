"""Run or recover one claimed cleanup attempt outside the app process."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime
import fcntl
from importlib import import_module
from pathlib import Path
from time import monotonic

from loguru import logger

from core.file_cleanup import forget_uncovered, run_cleanup, settle_held
from core.file_cleanup_catchup import catch_up_message_links
from core.file_cleanup_dates import DatesFill, covered_registrations, refresh
from core.file_cleanup_listed import WARNING_OUTCOME, told_only, warning_outcome
from core.file_cleanup_names import counted_only, sorting_rules, still_sorted
from core.file_cleanup_notes import leaving_notes, remember_failure, write_night_notes
from core.file_cleanup_start import EVERYTHING, start
from core.file_cleanup_state import CleanupReport, failure_category, first_start, is_activated, load_state
from core.file_cleanup_warned import find_warnings
from core.workspace_top_entries import undeclared_top_entries
from infra.database import write_transaction
from infra.outcome_events import record_outcome_event
from jobs import file_cleanup_day as day
from registry.holding import has_holding_prefix

_CUT_SHORT = "the cleanup was cut short"
_COUNTS = ("removed", "put_back", "kept", "held", "undeleted", "unread", "refused")
#: What a second attempt finds again, so the night's figure is the higher of the two.
_HIGHEST = ("lookalikes", "script_held", "repository_held", "record_passes")
_TERMINAL = ("ok", "ended")
_ATTEMPTED = "document.file_cleanup.attempted"
_DATES_FILLED = "document.file_cleanup.dates_filled"


@contextmanager
def _run_lock(db):
    """A process that still owns an attempt cannot be mistaken for a stopped one."""
    root = Path(db.execute("PRAGMA database_list").fetchone()[2])
    with root.with_suffix(".file-cleanup.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
        else:
            yield True


def needs_worker(db, now: datetime, *, recovery_only: bool = False, everything: bool = EVERYTHING) -> bool:
    # The worker starts the cleanup; the check at app start only settles.
    if not recovery_only and not is_activated(db, everything=everything):
        return True
    activated = first_start(load_state(db))
    if not activated:
        return False
    latest = day.latest(db)
    if latest and (latest[1] == "running" or _needs_notes(latest)):
        return True
    if recovery_only:
        return False
    return day.eligible(latest, day.record_key(now.date())) and day.is_due(db, now, activated)


def run_once(db, now: datetime | None = None, *, recovery_only: bool = False,
             everything: bool = EVERYTHING) -> None:
    """Recover a stopped predecessor, then run once if the current local day is due.

    On an install where the cleanup has not started, start it and do nothing else. A start for
    everything after the one for finished helpers' files holds up no night, made or put off.
    """
    current = _clock(now)
    if not needs_worker(db, current, recovery_only=recovery_only, everything=everything):
        return
    with _run_lock(db) as owns_attempt:
        if not owns_attempt:
            return
        # Retirement uses the plan API. Load it before a cold child acquires any write lock.
        import_module("plans.public")
        running = is_activated(db)
        if not recovery_only and not is_activated(db, everything=everything):
            start(db, now, everything=everything)
        if not running:
            return
        _recover(db, current)
        _finish_notes(db, now)  # Notes still owed go before a new night.
        if recovery_only:
            return
        current = _clock(now)
        result = day.claim(db, current)
        if result is not None:
            _attempt(db, current, result)
            _finish_notes(db, now)
            _fill_dates(db, current)


def _clock(now: datetime | None) -> datetime:
    """The time a caller fixed, or the time it is now: a computer can sleep for days between two of these."""
    return now or datetime.now().astimezone()


def _recover(db, now: datetime) -> None:
    latest = day.latest(db)
    if latest is None or latest[1] != "running":
        return
    key, _, result = latest
    report = CleanupReport()
    started = monotonic()
    try:
        settle_held(db, report, now=now)
    except Exception as error:
        logger.warning("file cleanup restart recovery: {}", failure_category(error))
    forget_uncovered(db, report)
    _counts(result, report, monotonic() - started)
    result["cleanup_unchecked"] = _CUT_SHORT
    _finish_attempt(db, key, now, result, _CUT_SHORT)


def _attempt(db, now: datetime, result: dict) -> None:
    report = CleanupReport()
    started = monotonic()
    cleanup_failure = None
    try:
        catch_up_message_links(db, now)
        run_cleanup(db, now=now, report=report)
        result.update(warning_outcome(db, now.date()))
    except Exception as error:
        cleanup_failure = failure_category(error)
    else:
        cleanup_failure = report.stopped
    forget_uncovered(db, report)
    _collect_work_areas(result, report, cleanup_failure)
    workspace_failure = _collect_workspace(db, result)
    _counts(result, report, monotonic() - started)
    _finish_attempt(db, day.record_key(now.date()), now, result, cleanup_failure or workspace_failure)


def _fill_dates(db, now: datetime) -> None:
    """Store the leave dates for the folders this night covers, after its removals and notes.

    Last, and apart: its failure is logged and counted, and changes nothing
    else -- not the night's status, not its notes, not whether it retries.
    """
    started = monotonic()
    try:
        fill = refresh(db, covered_registrations(db), now=now)
    except Exception as error:
        logger.warning("file cleanup dates: {}", failure_category(error))
        fill = DatesFill("failed", 0, 0)
    try:
        with write_transaction(db, scope="file_cleanup_dates_record") as connection:
            record_outcome_event(
                connection, dedupe_key=f"{_DATES_FILLED}:{day.night_label(day.record_key(now.date()))}",
                event_name=_DATES_FILLED, source="corsia", provenance="instrumented", ts=now.isoformat(),
                attributes={"result": fill.result, "stored": fill.stored, "unread": fill.unread,
                            "seconds": round(monotonic() - started, 3)})
    except Exception as error:
        logger.warning("file cleanup dates record: {}", failure_category(error))


def _collect_work_areas(result: dict, report: CleanupReport, failure: str | None) -> None:
    result["cleanup_unchecked"] = failure
    if failure is None:
        result["checked_work_areas"] = True
        result["unchecked_paths"] = sorted({str(path) for path in report.unread})
    elif report.unread:
        result["unchecked_paths"] = sorted(set(result.get("unchecked_paths", [])) | {str(path) for path in report.unread})
    findings = result.setdefault("leaving", {})
    for owner, entries in report.leaving.items():
        items = findings.setdefault(owner, {})
        for item in entries:
            items[str(item.path)] = (item.leaves.isoformat(), item.told.isoformat())
    # Every attempt settles what is held first, so a path in a holding folder is this attempt's to report again.
    # An attempt cut short may not have got there: its list stays, less what it did see leave or go back.
    settled = {_place(path) for path in (*report.removed, *report.finished, *report.kept, *report.put_back,
                                         *report.undeleted)}
    stuck = {path for path in result.get("stuck", []) if _place(Path(path)) not in settled
             and (failure is not None or not _in_holding(Path(path)))}
    undeleted, held = ({str(path) for path in paths} for paths in (report.undeleted, report.held))
    stuck.update((*map(str, report.refused), *undeleted, *held))
    result["stuck"] = sorted(stuck)
    # Those of them still wanted. One leaves this list only when this attempt saw it settled or recorded as left.
    result["still_wanted"] = sorted((stuck & set(result.get("still_wanted", []))) - undeleted | held)


def _in_holding(path: Path) -> bool:
    return has_holding_prefix(path.parent.name)


def _place(path: Path) -> Path:
    """Where an entry named in a holding folder belongs; any other path as it is."""
    return path.parent.parent / path.name if _in_holding(path) else path


def _collect_workspace(db, result: dict) -> str | None:
    if not is_activated(db, everything=True):
        return None  # The top folder's entries are no finished helper's.
    try:
        result["undeclared"] = sorted(undeclared_top_entries(db))
        result["workspace_unchecked"] = None
    except Exception as error:
        result["workspace_unchecked"] = failure_category(error.__cause__ or error)
    return result["workspace_unchecked"]


def _counts(result: dict, report: CleanupReport, seconds: float) -> None:
    for field in _COUNTS:
        result[field] = result.get(field, 0) + len(getattr(report, field))
    found = {"lookalikes": len(report.lookalikes), "script_held": report.script_held,
             "repository_held": report.repository_held, "record_passes": report.record_passes}
    result.update({field: max(result.get(field, 0), value) for field, value in found.items()})
    result["seconds"] = result.get("seconds", 0.0) + seconds


def _finish_attempt(db, key: str, now: datetime, result: dict, failure: str | None) -> None:
    result["notes_written"] = False
    if failure:
        logger.warning("file cleanup attempt {}: {}", result["attempt"], failure)
    status = _outcome(result, failure)
    with write_transaction(db, scope="finish_file_cleanup") as connection:
        day.save(connection, key, status, result, now)
        if status == "error":
            _record_attempt(connection, key, result, now)


def _outcome(result: dict, failure: str | None) -> str:
    """The attempt's status: a first failure is retried once that day (FK8), a second ends the night."""
    result["failure"] = failure
    result["failed_twice"] = bool(failure and result["attempt"] >= day.MAX_ATTEMPTS)
    return "ended" if result["failed_twice"] else "error" if failure else "ok"


def _record_attempt(connection, key: str, result: dict, now: datetime) -> None:
    """One health record per attempt, in the write that ends it. The counts are the night's so far."""
    record_outcome_event(
        connection, dedupe_key=f"{_ATTEMPTED}:{day.night_label(key)}:{result['attempt']}", event_name=_ATTEMPTED,
        source="corsia", provenance="instrumented", ts=now.isoformat(),
        attributes={"result": "failed" if result["failure"] else "ok", "attempt": result["attempt"],
                    "seconds": round(result["seconds"], 3), "stuck": len(result.get("stuck", [])),
                    **{field: result.get(field, 0) for field in (*_COUNTS, *_HIGHEST, *WARNING_OUTCOME, "unwarned")}},
    )


def _needs_notes(latest) -> bool:
    status, result = latest[1:]
    return status in _TERMINAL and not result.get("notes_written") and not result.get("notes_failed")


def _finish_notes(db, now: datetime | None) -> None:
    """Write the last night's notes. A night whose notes can't be written has failed, like any other failure.

    The write that marks them written also saves when that was. Their warnings count from then.
    """
    latest = day.latest(db)
    if latest is None or not _needs_notes(latest):
        return
    key, status, result = latest
    night = day.night_label(key)
    if key != day.record_key(_clock(now).date()):
        # Owed since an earlier day, so the dates listed then are too soon. The next night gives the warning.
        result["leaving"] = {}
    zone = now.tzinfo if now is not None else None
    try:
        written = False
        while not written:  # Sort again when what the paths were sorted by has changed since.
            rules = sorting_rules(db)
            warned = find_warnings(db, result.get("leaving", {}))
            result["unwarned"] = warned.unwarned
            unnamed, leaving = counted_only(db, result), leaving_notes(night, warned, zone)
            noted = {**result, "notes_written": True, "readers": warned.readers}
            noted["leaving"] = told_only(noted)  # Until its notes are written, a night needs the whole list.
            with write_transaction(db, scope="file_cleanup_night_notes") as connection:
                if written := still_sorted(connection, rules, warned.projects):
                    write_night_notes(connection, night, result, leaving, unnamed, warned.unwarned)
                    written_at = _clock(now)
                    day.save(connection, key, status, noted, written_at)
                    _record_attempt(connection, key, result, written_at)
    except Exception as error:
        logger.warning("file cleanup notes: {}", failure_category(error))
        status = _outcome(result, f"its notes could not be written: {failure_category(error)}")
        result["notes_failed"] = status == "ended"
        with write_transaction(db, scope="file_cleanup_note_failure") as connection:
            if result["notes_failed"]:
                remember_failure(connection, night, result["failure"])
            failed_at = _clock(now)
            day.save(connection, key, status, result, failed_at)
            _record_attempt(connection, key, result, failed_at)
