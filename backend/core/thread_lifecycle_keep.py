"""The one Keep answer both retention deleters act on (cebertowicz/corsia#4254).

A deleter never decides for itself whether an entry is kept. It asks here, once for
a whole batch of paths, and acts on four answers. Only ``NOT_KEPT`` lets it remove:

- ``KEPT`` — the reader says the entry is kept and its leave date is after ``now``.
- ``NOT_KEPT`` — not kept, kept but its leave date has come, or the platform's own
  entry in a thread folder, which goes with that folder.
- ``PROTECTED`` — cleanup never removes it, whatever its age: a registered
  repository or one of its working copies overlaps it, the person owns something at
  or under it, or it is an uploads folder holding a file the person attached. The
  reader leaves these out of its entries because cleanup cannot reach them, which
  is not the same as nothing holding them. While a registered repository can't list
  all its working copies, any linked working copy may be one of them, so every entry
  that holds one, is one or sits inside one is protected too.
- ``UNKNOWN`` — the reader could not answer, or no work area it read holds the path.
  This is a real answer, never read as ``NOT_KEPT``: an entry whose Keep period cannot
  be checked is left alone.

The periods, the 90 days and the rollout floor belong to the reader
(``registry.keep_state``); this module adds no number of its own and never raises
for a read that fails.

The registrations and projects are read. When they cannot be, every answer is
``UNKNOWN`` and nothing is removed until they can: a registration that cannot be read
is not an empty inventory, and a working copy removed by mistake cannot be put back.
"""

from __future__ import annotations

import errno
import sqlite3
import stat
from datetime import datetime
from pathlib import Path

from loguru import logger

from core.thread_lifecycle_paths import remove_tree
from registry import keep_state as reader
from registry.entry_index import EntryIndex
from registry.keep_areas import AGENT_WORK_FOLDERS, WorkAreas
from registry.keep_walk import entry_facts, in_linked_copy

#: The reader holds this entry: its Keep period has not ended.
KEPT = "kept"
#: Cleanup may remove this entry: nothing holds it, or its period has ended.
NOT_KEPT = "not_kept"
#: Cleanup never removes this entry: a repository's, the person's own, or attached.
PROTECTED = "protected"
#: The reader could not answer, so nothing may be concluded from it.
UNKNOWN = "unknown"

#: Why a deleter leaves an entry it was not told it may remove, for its log line.
WHY_LEFT = {
    KEPT: "its Keep period has not ended",
    PROTECTED: "cleanup never removes a repository's, the person's own or attached files",
}

#: Reads that fail leave the answer unknown rather than raising into a deleter.
_UNREADABLE = (sqlite3.Error, OSError, RuntimeError, ValueError)


def keep_verdicts(db, workspace: Path, now: datetime,
                  paths: list[Path], *, facts: dict | None = None,
                  index: EntryIndex | None = None) -> dict[Path, str]:
    """Answer KEPT, NOT_KEPT, PROTECTED or UNKNOWN for each path, reading the reader once.

    One ``WorkAreas`` for the batch, one ``entries_for``, one ``collect_marks`` and
    one rollout date, then the reader's own ``keep_state`` and ``leave_date`` per
    entry. Nothing is built at all for an empty list.

    The reader keys its answers by the text of each path it is given. ``given`` is
    the one map from that text back to the deleter's own path, used for every
    answer, so a path is answered under exactly the spelling the deleter holds.

    ``facts`` gives ``registry.keep_walk.entry_facts`` for entries the caller has
    already walked; an entry it leaves out is walked here. A caller that asks again
    for the same paths passes the ``index`` it keeps.
    """
    if not paths:
        return {}
    given = {str(path): path for path in paths}
    protected: set[str] = set()
    try:
        areas = WorkAreas(db, workspace=workspace)
        if not areas.valid:  # A registration or a project could not be read.
            return _unknown(paths)
        index = index or EntryIndex()
        locations = areas.entries_for(list(given), protected=protected, index=index)
        if not areas.valid:  # The ownership lookup failed on the way here.
            return _unknown(paths)
        marks = reader.collect_marks(db, list(locations.values()), areas=areas, index=index)
        rollout = reader.rollout_date(db)
    except _UNREADABLE as exc:
        logger.warning("Keep reader could not answer for {} paths: {!r}", len(paths), exc)
        return _unknown(paths)

    # What is left is the platform's own entry in a thread folder, which goes with it, or a
    # path no scope holds: its project's folder changed after the deleter listed it.
    answers: dict[Path, str] = {path: NOT_KEPT for path in paths}
    answers.update((given[key], PROTECTED) for key in protected)
    answers.update((path, UNKNOWN) for key, path in given.items()
                   if key not in locations and key not in protected and not areas.covers_place(path, index))
    for key, location in locations.items():
        entry = given[key]
        try:
            state = reader.keep_state(
                key, db, now, areas=areas, location=location, marks=marks, facts=facts,
            )
            if state is None:  # The reader refuses the entry: not one of its own.
                continue
            leave, _shown = reader.leave_date(state, db, now, rollout=rollout)
            answers[entry] = KEPT if state["kept"] and leave > now else NOT_KEPT
        except _UNREADABLE as exc:
            logger.warning("Keep reader could not answer for {}: {!r}", entry, exc)
            answers[entry] = UNKNOWN
    if areas.unlisted:
        _protect_linked_copies(answers, areas.unlisted, facts or {})
    return answers


def _protect_linked_copies(answers: dict[Path, str], unlisted: dict[Path, Exception], facts: dict) -> None:
    """Protect each entry about to go that may be a working copy of a repository that couldn't list its own.

    ``facts`` holds what the caller walked; an entry it leaves out is walked here.
    """
    logger.warning(
        "cleanup leaves every linked working copy: {} registered repositories could not list theirs: {}",
        len(unlisted), "; ".join(f"{repo} ({error!r})" for repo, error in unlisted.items()),
    )
    seen: dict[Path, bool] = {}
    for path, answer in answers.items():
        if answer != NOT_KEPT:
            continue
        try:
            if in_linked_copy(path, seen) or (facts.get(path) or entry_facts(path)).linked_copy is not False:
                answers[path] = PROTECTED
        except OSError as exc:
            logger.warning("Keep reader could not answer for {}: {!r}", path, exc)
            answers[path] = UNKNOWN


def purge_folders(db, workspace: Path, now: datetime,
                  purged: list[tuple[str, Path]], report) -> None:
    """Remove each purged thread's folder, sparing what Keep still holds.

    Every folder is listed first and the reader is asked once for all of them: one
    ask reads every durable registration, so asking per folder would cost folders
    times registrations on a night many threads are purged.

    A folder goes whole, as before, when nothing in it is held. When something is
    held, only the rest goes here and the folder stays: the sweep asks again on a
    later night, and once the last held entry's period has ended the whole folder
    goes then. No state remembers the partial removal. A folder holding something
    cleanup never removes (the person's own file, a repository's working copy, a
    file the person attached) stays for good with only that in it.

    A folder that is missing, a symbolic link or a plain file is removed exactly as
    before, with no reader call and never by listing through the link. A folder
    that cannot be listed or removed is counted and left for a later sweep, and the
    others go on.
    """
    from registry import service as registry_service

    listed: list[tuple[str, Path, list[Path]]] = []
    for sid, thread_root in purged:
        try:
            found = _purge_candidates(thread_root) if _is_directory(thread_root) else []
        except OSError as exc:
            _folder_error(report, sid, exc)
            continue
        listed.append((sid, thread_root, found))
    verdicts = keep_verdicts(
        db, workspace, now, [path for _sid, _root, found in listed for path in found],
    )
    for sid, thread_root, found in listed:
        try:
            _purge_one(thread_root, found, verdicts, report)
        except OSError as exc:
            _folder_error(report, sid, exc)
            continue
        registry_service.retire_missing_temporary_under(
            thread_root, parent_thread_id=sid, db=db, include_archived=True,
        )


def _folder_error(report, sid: str, exc: OSError) -> None:
    """The purge is committed and a later sweep retries what is left."""
    report.purge_cleanup_errors += 1
    logger.warning("retention kept purged thread {} files: {}", sid, exc)


def _purge_one(thread_root: Path, candidates: list[Path], verdicts: dict[Path, str],
               report) -> None:
    """Remove one purged folder whole, or only what the reader does not hold."""
    if all(verdicts.get(path, UNKNOWN) == NOT_KEPT for path in candidates):
        remove_tree(thread_root)
        return
    for path in candidates:
        verdict = verdicts.get(path, UNKNOWN)
        if verdict == NOT_KEPT:
            _remove_candidate(path, report)
        elif verdict == UNKNOWN:
            report.purge_cleanup_errors += 1
            logger.warning("purge kept {}: the Keep reader could not say", path)
        else:
            logger.info("purge kept {}: {}", path, WHY_LEFT[verdict])
    _drop_empty_work_folders(thread_root)


def _unknown(paths: list[Path]) -> dict[Path, str]:
    return {path: UNKNOWN for path in paths}


def _purge_candidates(thread_root: Path) -> list[Path]:
    """What taking the whole folder would take: its own children, with a real
    ``working/`` or ``scratch/`` answered by its children in place of itself."""
    candidates: list[Path] = []
    for child in sorted(thread_root.iterdir()):
        if child.name in AGENT_WORK_FOLDERS and _is_directory(child):
            candidates.extend(sorted(child.iterdir()))
        else:
            candidates.append(child)
    return candidates


def _remove_candidate(path: Path, report) -> None:
    """Remove one candidate cleanup may take; a failure counts and the rest go on."""
    try:
        if _is_directory(path):
            remove_tree(path)
        else:
            path.unlink()
    except OSError as exc:
        report.purge_cleanup_errors += 1
        logger.warning("purge kept {} after a filesystem error: {}", path, exc)


def _drop_empty_work_folders(thread_root: Path) -> None:
    """Drop ``working/`` and ``scratch/`` once nothing is left in them; a folder still
    holding an entry is the normal case, and either way the thread folder stays."""
    for name in AGENT_WORK_FOLDERS:
        folder = thread_root / name
        if not _is_directory(folder):
            continue
        try:
            folder.rmdir()
        except OSError as exc:
            if exc.errno not in (errno.ENOTEMPTY, errno.EEXIST):
                raise


def _is_directory(path: Path) -> bool:
    """Whether this is a real directory, read by lstat so a link is never followed.

    A missing path is not one; any other failure raises rather than guessing.
    """
    try:
        return stat.S_ISDIR(path.lstat().st_mode)
    except FileNotFoundError:
        return False