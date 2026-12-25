"""Start the nightly file cleanup on an install, once for each of two extents.

It starts with finished helpers' files only. The start for every work area is the same
work with ``everything``; made after the first, it leaves the helpers' date as it is and
gives everything else its own (``registry.keep_state.first_wait``).

FK9: nothing that exists at the start leaves for 14 days, or 7 for the files of a helper that has
finished, and what a shared document, a skill or an agent's instructions points to is marked
Keep that day, in every folder: a helper at work now may finish next week. Documents are
read and folders listed before the write lock is taken. The Keeps, the start date and
the health record then commit together, so a stop at any point leaves all of it or
none, and the next check tries again.

An inventory that can't be read, or a folder of documents or instructions that can't be
listed, puts the start off: starting without it could let something pointed to leave.
The health record says so, once a day for each reason. One document that can't be read does not put it
off, nor does a work area that can't be listed: each is counted, and a night takes
nothing from an area it can't list. A mention written into a document after it was read
is missed; the first wait is there for that.

Listing and reading take minutes on a large install. An attempt that got that far and
stopped is made again on the next local day; one that stopped before, at the next check.

Approved file keep and cleanup design, project owner's decisions 2026-12-01, 2026-12-21 and 2026-12-25.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import datetime, timezone
import io
from itertools import chain
import os
from pathlib import Path
import stat
from time import monotonic

from loguru import logger

from core.file_cleanup_judge import Standing, WorkFolder, list_entries, spelled_index, work_folders
from core.file_cleanup_pointers import REACH, Pointers, comparable
from core.file_cleanup_state import CleanupReport, activate, failure_category, is_activated, parse_instant
from infra.darwin_resource_policy import background_disk_io
from infra.database import write_transaction
from infra.outcome_events import record_outcome_event
from registry.file_types import extension_type
from registry.keep_areas import WorkAreas
from registry.keep_store import write_entry_keeps, write_resolved_keep
from tools.host_path_resolution import containment_key
from tools.search_scope import SKIPPED_NAMES

_STARTED = "document.file_cleanup.started"
_STOPPED = "document.file_cleanup.start_stopped"
#: Where a workspace's or a project's documents and instructions are.
_SCOPE_DOCUMENTS = ("shared", "context")
#: A web page is a document someone made to share, whatever type the Files list gives it.
_WEB_PAGES = (".html", ".htm")
_CHUNK = 1 << 20
#: What the nightly job starts: finished helpers' files only, or with True every work area's.
EVERYTHING = False


class CannotStart(Exception):
    """The start is put off until the next check, for one of the health record's reasons."""

    def __init__(self, reason: str, unlisted: int | None = None):
        super().__init__(reason)
        self.reason, self.unlisted = reason, unlisted


@dataclass
class _Reading:
    """What reading the documents found."""

    pointed: set[Path] = field(default_factory=set)
    documents: int = 0
    unread: int = 0
    unlisted: int = 0  # whole folders of documents or instructions; one is enough to put the start off


def start(db, now: datetime | None = None, *, everything: bool = EVERYTHING) -> bool:
    """Mark what is pointed to and start the cleanup; say whether this call started it. Removes nothing."""
    if is_activated(db, everything=everything):
        return False
    began = now or datetime.now().astimezone()
    areas = WorkAreas(db)
    if not areas.valid:
        _record_stopped(db, began, CannotStart("inventory"), listed=False, everything=everything)
        return False
    try:
        return _start(db, areas, now, everything)
    except CannotStart as stop:
        _record_stopped(db, began, stop, listed=True, everything=everything)
        return False
    except Exception:
        _record_stopped(db, began, CannotStart("failed"), listed=True, everything=everything)
        raise


def _covers(everything: bool) -> str:
    """Which start this is, in the health records."""
    return "everything" if everything else "finished_helpers"


def _start(db, areas: WorkAreas, now: datetime | None, everything: bool) -> bool:
    began, report = monotonic(), CleanupReport()
    with background_disk_io():
        folders = list(work_folders(areas, report))
        entries = list_entries(areas, report)
        standing = Standing(db, areas, entries, spelled_index(entries))
        if not areas.valid:
            raise CannotStart("inventory")
        unlisted = set(report.unread)  # Each area was listed twice.
        # Every agent's instructions are in there, so nobody knows what they point to.
        if every_agent := sum(path.name == ".threads" for path in unlisted):
            raise CannotStart("documents", every_agent)
        entries = [entry for entry in entries if standing.allows(entry)]
        reading = _read_documents(areas, folders, Pointers(areas.workspace, areas.scopes, entries))
        if reading.unlisted:
            raise CannotStart("documents", reading.unlisted)
    now = now or datetime.now(timezone.utc)
    at = now.astimezone(timezone.utc).isoformat()
    with write_transaction(db, scope="file_cleanup_start") as connection:
        if is_activated(connection, everything=everything):
            return False
        # Read before the new Keeps are written: one on the same path replaces the date needed here.
        promised = _scratch_promises(connection, folders)
        write_entry_keeps(sorted(map(str, reading.pointed)), at=at, db=connection)
        for folder, (kept_at, by_id) in promised.items():
            write_resolved_keep(str(folder), kind="agent", by_id=by_id, source="manual", db=connection, at=kept_at)
        activate(connection, now, everything=everything)
        record_outcome_event(
            connection, dedupe_key=f"{_STARTED}:{_covers(everything)}", event_name=_STARTED, source="corsia",
            provenance="instrumented", ts=at,
            attributes={"covers": _covers(everything), "entries": len(entries), "pointed_to": len(reading.pointed),
                        "documents": reading.documents, "unread": reading.unread, "unlisted": len(unlisted),
                        "seconds": round(monotonic() - began, 3)})
    return True


def waits_for_tomorrow(db, now: datetime) -> bool:
    """Whether an attempt to start already listed the work areas and stopped on this local day."""
    day = f"{_STOPPED}:{now.date().isoformat()}:listed"
    return db.execute("SELECT 1 FROM outcome_events WHERE dedupe_key>? AND dedupe_key<? LIMIT 1",
                      (f"{day}:", f"{day};")).fetchone() is not None


def record_crash(db, began: datetime, *, everything: bool = EVERYTHING) -> None:
    """Record that the process making an attempt died. How far it got is unknown, so it counts as far."""
    if not is_activated(db, everything=everything):
        _record_stopped(db, began, CannotStart("crashed"), listed=True, everything=everything)


def _record_stopped(db, began: datetime, stop: CannotStart, *, listed: bool, everything: bool) -> None:
    """Say in the health record that the start is put off, once for each reason on the local day the attempt began."""
    logger.warning("file cleanup did not start, {} tries again: {}",
                   "the next day" if listed else "the next check", stop.reason)
    key = f"{_STOPPED}:{began.date().isoformat()}:{'listed' if listed else 'early'}:{stop.reason}"
    if db.execute("SELECT 1 FROM outcome_events WHERE dedupe_key=?", (key,)).fetchone():
        return
    counted = {} if stop.unlisted is None else {"unlisted": stop.unlisted}
    with write_transaction(db, scope="file_cleanup_start") as connection:
        record_outcome_event(
            connection, dedupe_key=key, event_name=_STOPPED, source="corsia", provenance="instrumented",
            ts=began.isoformat(), attributes={"covers": _covers(everything), "reason": stop.reason, **counted})


def _scratch_promises(db, folders: list[WorkFolder]) -> dict[Path, tuple[str, str | None]]:
    """The scratch folders an agent was told it kept whole, each with its newest such Keep's date and maker.

    A Keep on anything inside ``scratch`` used to say it kept the whole folder. It
    still does for those already made, until they would have ended.
    """
    scratch = {containment_key(folder.path): folder.path for folder in folders if folder.parts[2:] == ("scratch",)}
    newest: dict[Path, tuple[str, str | None]] = {}
    for path, kept_at, by_id in db.execute(
            "SELECT path,kept_at,kept_by_id FROM file_keeps WHERE kept_by_kind='agent' AND source='manual'"):
        for parent in Path(path).parents:
            folder = scratch.get(containment_key(parent))
            if folder is not None:
                known = newest.get(folder)
                if known is None or parse_instant(known[0]) < parse_instant(kept_at):
                    newest[folder] = (kept_at, by_id)
    return newest


def _read_documents(areas: WorkAreas, folders: list[WorkFolder], pointers: Pointers) -> _Reading:
    """Follow the paths in every scope's documents and in each agent's own instructions and skills."""
    reading = _Reading()
    for scope in dict.fromkeys(areas.scopes):
        documents = (path for name in _SCOPE_DOCUMENTS for path in _files(scope / name, reading) if _is_document(path))
        # A skill is its whole folder: its scripts are instructions as much as its text.
        for path in chain(documents, _files(scope / "skills", reading)):
            _read(path, reading, pointers, scope)
    for folder in folders:
        if len(folder.parts) != 2:
            continue
        # Only ``context/*.md`` is delivered to the agent; below it are captures it is never given.
        instructions = [path for path in _files(folder.path / "context", reading, deep=False) if path.suffix == ".md"]
        for path in (*instructions, *_files(folder.path / "skills", reading)):
            _read(path, reading, pointers, folder.scope, folder.owner)
    return reading


def _is_document(path: Path) -> bool:
    """A web page, or a document by the type the Files list gives it; not the data, logs and code beside one.

    A link always counts.
    """
    return extension_type(path) == "document" or path.suffix.lower() in _WEB_PAGES or path.is_symlink()


def _is_skipped(name: str) -> bool:
    """Hidden, or made by a tool: what an agent's own search leaves out."""
    return name.startswith(".") or name in SKIPPED_NAMES


def _files(root: Path, reading: _Reading, *, deep: bool = True) -> Iterator[Path]:
    """The files under one documents folder, and its links to folders, which are not followed.

    What an agent's own search leaves out is left out here.
    ``root`` itself is counted apart from a folder inside it when it can't be listed.
    """
    def unlisted(error: OSError) -> None:
        if error.filename is None or Path(error.filename) == root:
            if not isinstance(error, (FileNotFoundError, NotADirectoryError)):
                reading.unlisted += 1
                logger.warning("file cleanup start could not list a documents folder: {}", failure_category(error))
        elif not isinstance(error, FileNotFoundError):  # Gone since the listing is nothing unread.
            _count_unread(reading, error)

    for folder, inside, files in os.walk(root, onerror=unlisted):
        inside[:] = [name for name in inside if not _is_skipped(name)]
        for name in files:
            if not _is_skipped(name):
                yield Path(folder, name)
        for name in inside:
            if os.path.islink(os.path.join(folder, name)):
                yield Path(folder, name)
        if not deep:
            inside.clear()


def _count_unread(reading: _Reading, error: OSError) -> None:
    reading.unread += 1
    logger.warning("file cleanup start could not read a document: {}", failure_category(error))


def _read(path: Path, reading: _Reading, pointers: Pointers, scope: Path, agent: str | None = None) -> None:
    """Add what one document points to. A link points where it leads, and what it leads to is read."""
    if reading.unlisted:
        return  # The start is put off already; what is left is only counted.
    try:
        if path.is_symlink():
            target = comparable(os.path.realpath(path))
            reading.pointed |= pointers.in_text(target, scope=scope, agent=agent)
        # Never waits for the other end of a pipe.
        with open(os.open(path, os.O_RDONLY | os.O_NONBLOCK | getattr(os, "O_CLOEXEC", 0)), "rb") as raw:
            if not stat.S_ISREG(os.fstat(raw.fileno()).st_mode) or b"\0" in raw.read(8192):
                return
            raw.seek(0)
            for text, until in _windows(raw):
                reading.pointed |= pointers.in_text(text, scope=scope, agent=agent, until=until)
    except FileNotFoundError:
        return  # Gone since the listing, or a link to nothing.
    except OSError as error:
        _count_unread(reading, error)
        return
    reading.documents += 1


def _windows(raw) -> Iterator[tuple[str, int]]:
    """A file's text in pieces, each with where the next one takes over, so no path is cut in two."""
    text = io.TextIOWrapper(raw, encoding="utf-8", errors="replace", newline="")
    held = ""
    while more := text.read(_CHUNK):
        held += comparable(more)
        until = max(0, len(held) - REACH)
        yield held, until
        # One character more is kept, to tell where a path starts; it is a duplicate, never a gap.
        held = held[max(0, until - 1):]
    yield held, len(held)
