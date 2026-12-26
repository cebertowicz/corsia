"""Run or recover one claimed cleanup attempt outside the app process."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime
import fcntl
from importlib import import_module
from pathlib import Path
from time import monotonic

from loguru import logger

from core.file_cleanup import run_cleanup, settle_held
from core.file_cleanup_catchup import catch_up_message_links
from core.file_cleanup_names import counted_only
from core.file_cleanup_notes import leaving_notes, write_night_notes
from core.file_cleanup_state import CleanupReport, failure_category, load_state
from core.file_cleanup_warned import find_warnings
from core.workspace_top_entries import undeclared_top_entries
from infra.database import write_transaction
from infra.outcome_events import record_outcome_event
from jobs import file_cleanup_day as day

_CUT_SHORT = "the cleanup was cut short"
_COUNTS = ("removed", "put_back", "kept", "held", "unread", "refused")
_TERMINAL = ("ok", "ended")
_ATTEMPTED = "document.file_cleanup.attempted"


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


def needs_worker(db, now: datetime, *, recovery_only: bool = False) -> bool:
    activated = load_state(db).get("activated_at")
    if not activated:
        return False
    latest = day.latest(db)
    if latest and (latest[1] == "running" or _needs_notes(latest)):
        return True
    if recovery_only:
        return False
    return day.eligible(latest, day.record_key(now.date())) and day.is_due(db, now, activated)


def run_once(db, now: datetime | None = None, *, recovery_only: bool = False) -> None:
    """Recover a stopped predecessor, then run once if the current local day is due."""
    current = now or datetime.now().astimezone()
    zone = now.tzinfo if now is not None else None
    if not needs_worker(db, current, recovery_only=recovery_only):
        return
    with _run_lock(db) as owns_attempt:
        if not owns_attempt:
            return
        # Retirement uses the plan API. Load it before a cold child acquires any write lock.
        import_module("plans.public")
        _recover(db, current)
        _finish_notes(db, current, zone)  # Notes still owed go before a new night.
        if recovery_only:
            return
        current = now or datetime.now().astimezone()
        result = day.claim(db, current)
        if result is not None:
            _attempt(db, current, result)
            _finish_notes(db, current, zone)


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
    except Exception as error:
        cleanup_failure = failure_category(error)
    else:
        cleanup_failure = report.stopped
    _collect_work_areas(result, report, cleanup_failure)
    workspace_failure = _collect_workspace(db, result)
    _counts(result, report, monotonic() - started)
    _finish_attempt(db, day.record_key(now.date()), now, result, cleanup_failure or workspace_failure)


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
        for path, due, repository in entries:
            items[str(path)] = (due.isoformat(), repository)
    stuck = set(result.get("stuck", []))
    stuck.difference_update(str(path) for path in (*report.removed, *report.finished, *report.kept))
    stuck.update(str(path) for path in (*report.refused, *report.held))
    result["stuck"] = sorted(stuck)


def _collect_workspace(db, result: dict) -> str | None:
    try:
        result["undeclared"] = sorted(undeclared_top_entries(db))
        result["workspace_unchecked"] = None
    except Exception as error:
        result["workspace_unchecked"] = failure_category(error.__cause__ or error)
    return result["workspace_unchecked"]


def _counts(result: dict, report: CleanupReport, seconds: float) -> None:
    for field in _COUNTS:
        result[field] = result.get(field, 0) + len(getattr(report, field))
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
                    **{field: result[field] for field in _COUNTS}},
    )


def _needs_notes(latest) -> bool:
    status, result = latest[1:]
    return status in _TERMINAL and not result.get("notes_written") and not result.get("notes_failed")


def _finish_notes(db, now: datetime, zone) -> None:
    """Write the last night's notes. A night whose notes can't be written has failed, like any other failure."""
    latest = day.latest(db)
    if latest is None or not _needs_notes(latest):
        return
    key, status, result = latest
    night = day.night_label(key)
    try:
        warned = find_warnings(db, result.get("leaving", {}))
        unnamed, leaving = counted_only(db, result), leaving_notes(night, warned, zone)
        with write_transaction(db, scope="file_cleanup_night_notes") as connection:
            write_night_notes(connection, night, result, leaving, unnamed, warned.unwarned)
            day.save(connection, key, status, {**result, "notes_written": True}, now)
            _record_attempt(connection, key, result, now)
    except Exception as error:
        logger.warning("file cleanup notes: {}", failure_category(error))
        status = _outcome(result, f"its notes could not be written: {failure_category(error)}")
        result["notes_failed"] = status == "ended"
        with write_transaction(db, scope="file_cleanup_note_failure") as connection:
            day.save(connection, key, status, result, now)
            _record_attempt(connection, key, result, now)
