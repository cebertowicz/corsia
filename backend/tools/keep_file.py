"""An agent's Keep call: the agent's way into the one Keep mark.

Keep is one mark on one entry — the top-level item in a work area — set the same
way by a person and by an agent (approved file keep and cleanup design, FK2).
The person sets it through ``PATCH /api/artifacts/{id}/keep``; this is the agent's
route to the same writer, ``registry.keep_store.write_keep``, with no second mark,
table or reader.

It adds no permission of its own. Whose files these are comes from the thread that
owns the folder, the parent test delegation already uses, and the one answer to which
agent cleanup warns about them (``core.file_cleanup_warned``). Whether the caller may
reach the path comes from the two checks a file write already passes: the sandbox
boundary and the scope's shared write policy. The work areas are read from the root
every scope resolves from, so a project agent's own files are its own, and what
stays and when it leaves is read back from the one reader the Files list uses
(``registry.keep_state``), never computed a second way.

Checks run in this order, each refusing with nothing written:

1. the work areas are readable, and the path is an entry cleanup can remove
   (``registry.keep_areas.WorkAreas.entry_for``);
2. it is the caller's own folder, a direct worker's folder in the caller's own
   scope, or a folder cleanup warns the caller about now — a peer's files are refused;
3. the caller could write it, on both checks a file write passes (skipped only
   when 2 passed on another agent's folder);
4. the path exists;
5. the cleanup start date reads, so the leave date can be answered.

Checks 1 to 3 read only the path, never the disk, so a path the caller may not
reach is refused the same way whether or not it exists: like the file tools, the
tool reveals nothing about a path before the boundary admits it.
"""

from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
from typing import Any

from loguru import logger

from tools.base import Tool

#: 4. Nothing to keep: the path names no file or folder.
MISSING = "Error: {path} does not exist."
#: 1a. The work areas, or which agent cleanup warns, could not be read, so the answer is unknown
#: rather than "no".
INVENTORY_UNAVAILABLE = (
    "Error: Could not check cleanup status for {path}. No Keep was added. "
    "Check again when the work areas are available."
)
#: 1b. Cleanup never reaches this path, so there is no Keep period to restart.
NOT_AN_ENTRY = "Error: Keep does not apply to {path}. No mark was added."
#: 2. Another thread's files, or a worker's outside the caller's own scope, that cleanup
#: does not warn the caller about.
NOT_YOURS = (
    "Error: You can keep work in your own folder, a direct worker's folder in "
    "the same scope, or a folder cleanup warns you about. Ask the owning agent to keep {path}."
)
#: 5. The cleanup start date cannot be read, so the leave date cannot be answered.
#: Read before the mark, so this always means nothing was written.
NO_ROLLOUT = "Error: Could not read the cleanup start date. No Keep was added."
#: After the mark: the Keep landed, so the answer says so rather than rolling back,
#: and it does not open with "Error:", which an agent reads as a failed call to retry.
READBACK_FAILED = "Kept {entry}. Its leave date could not be read: {error}"


def _agent_folder(path: Path) -> Path | None:
    """The thread's own folder that holds this path, read as registry ownership reads it.

    A path under any ``.threads/<id>`` belongs to that thread's work area, at any
    depth below it.
    """
    parts = path.parts
    for index, part in enumerate(parts):
        if part == ".threads" and index + 1 < len(parts):
            return Path(*parts[:index + 2])
    return None


def _is_child_of(db, thread_id: str, parent_id: str | None) -> bool:
    """Whether this thread's parent is that thread, through either parent column.

    The same test delegation uses for a child's own turn (``COALESCE`` of
    ``parent_thread_id`` and ``spawned_by``). A hidden subagent registers
    ``spawned_by``; a visible chat registers ``parent_thread_id``.
    """
    if not parent_id:
        return False
    row = db.execute(
        "SELECT 1 FROM threads WHERE id=? AND COALESCE(parent_thread_id, spawned_by)=?",
        (thread_id, parent_id),
    ).fetchone()
    return row is not None


def _is_direct_worker(db, target: Path, owner: str, caller: str | None) -> bool:
    """Whether ``owner`` is a direct worker of ``caller`` whose own folder holds this path.

    Both folders come from the one layout owner, ``core.thread_lifecycle_paths.thread_dir``,
    resolved from the root every scope resolves from. So a worker registered under
    another project, or the same worker id under another project's folder, is not
    this caller's: the folder has to be the caller's own scope's ``.threads/<id>``.
    """
    if not _is_child_of(db, owner, caller):
        return False
    from core.thread_lifecycle_paths import thread_dir
    from infra import config
    from infra.queries import get_thread_project_id

    root = config.WORKSPACE
    worker_folder = thread_dir(db, owner, get_thread_project_id(owner, db), root)
    caller_folder = thread_dir(db, caller, get_thread_project_id(caller, db), root)
    return (
        worker_folder is not None
        and caller_folder is not None
        and worker_folder.parent == caller_folder.parent
        and target.is_relative_to(worker_folder)
    )


def _is_warned(db, folder: Path, caller: str | None) -> bool:
    """Whether cleanup warns ``caller`` about the files in this agent's folder now.

    Asked again at each call: having been sent a note is no permission. Raises when it cannot be read.
    """
    from core.file_cleanup_warned import WarnedAgents

    return bool(caller) and WarnedAgents(db).agent_for(folder) == caller


def _refuse_others(db, path: str, target: Path, folder: Path, caller: str | None) -> str | None:
    """Why the caller may not keep files in another agent's folder, or None when it may.

    A direct worker's folder in the caller's own scope passes on the parent test and
    the layout alone, and a folder cleanup warns the caller about on that alone (Keep
    is a mark and changes no file). Anything else is a peer's work.
    """
    from core.file_cleanup_state import failure_category

    if _is_direct_worker(db, target, folder.name, caller):
        return None
    try:
        warned = _is_warned(db, folder, caller)
    except Exception as error:  # Refused, but not as a peer: a later call may be allowed.
        logger.warning("keep_file could not check which agent is warned: {}", failure_category(error))
        return INVENTORY_UNAVAILABLE.format(path=path)
    return None if warned else NOT_YOURS.format(path=path)


def _rollout(db) -> str | None:
    """The stored rollout date, read before anything is written."""
    row = db.execute(
        "SELECT rolled_out_at FROM file_cleanup_rollout WHERE singleton=1"
    ).fetchone()
    return row[0] if row else None


def _mark(path: Path, *, thread_id: str | None, db) -> None:
    """Write the one Keep mark, as an agent's manual Keep."""
    from registry.keep_store import write_keep

    write_keep(path, kind="agent", by_id=thread_id, source="manual", db=db)


def _answer(path: str, entry: Path, db, *, rollout: str, areas, location) -> str:
    """Read back what stays and when it leaves, from the Files list's own reader."""
    from registry.keep_state import keep_state, leave_date

    now = datetime.now(timezone.utc)
    state = keep_state(str(entry), db, now, areas=areas, location=location)
    if state is None:  # Not reachable after the entry check; refuse rather than guess.
        return NOT_AN_ENTRY.format(path=path)
    leave, _shown = leave_date(state, db, now, rollout=rollout)
    return json.dumps({
        "path": path,
        "entry": str(entry),
        "entry_kind": "folder" if entry.is_dir() else "file",
        "leave_date": leave.isoformat(),
    })


def keep_file(
    path: str, *, workspace: Path, allowed_dir: Path | None, thread_id: str | None,
) -> str:
    """Keep one path for its caller, or refuse without writing anything.

    Runs on the database lane: the write boundary reads repository policy, and
    every check here reads the same connection.
    """
    from infra import config
    from infra.database import get_db
    from infra.queries import get_thread_project_id
    from registry.keep_areas import WorkAreas
    from registry.keep_state import _date
    from registry.shared_documents import workspace_write_requires_review
    from tools.filesystem_gate import join_and_resolve, resolve_path

    db = get_db()
    try:
        target = join_and_resolve(path, workspace)

        # The work areas every scope resolves from, not the caller's own folder:
        # the Files list reads them this way, so a project agent's own files are
        # entries here exactly as they are in the pane.
        areas = WorkAreas(db)
        if not areas.valid:
            return INVENTORY_UNAVAILABLE.format(path=path)
        location = areas.entry_for(str(target))
        if not areas.valid:  # The ownership lookup failed on the way here.
            return INVENTORY_UNAVAILABLE.format(path=path)
        if location is None:
            return NOT_AN_ENTRY.format(path=path)

        # Whose files these are. The caller's own folder passes to the write boundary.
        folder = _agent_folder(target)
        others = folder if folder is not None and folder.name != thread_id else None
        if others is not None and (refusal := _refuse_others(db, path, target, others, thread_id)):
            return refusal

        if others is None:
            try:
                resolve_path(
                    str(target), workspace, allowed_dir, for_write=True, thread_id=thread_id,
                )
                # The scope's own write policy, the one a file write passes: a
                # caller that could not write here cannot Keep it either.
                project_id = get_thread_project_id(thread_id, db) if thread_id else None
                if workspace_write_requires_review(
                    target, thread_id=thread_id or "", project_id=project_id,
                    workspace=config.WORKSPACE,
                ):
                    return NOT_YOURS.format(path=path)
            except PermissionError as error:
                return f"Error: {error}"

        if not target.exists():  # Read only once the boundary admits the path.
            return MISSING.format(path=path)

        rollout = _rollout(db)
        if rollout is None:
            return NO_ROLLOUT
        try:
            # The reader's own parse, so a malformed date is refused before the
            # mark instead of raised after it. One date rule stays the reader's.
            _date(rollout)
        except (AttributeError, TypeError, ValueError):
            return NO_ROLLOUT

        _mark(target, thread_id=thread_id, db=db)
        entry = location[1]
        try:
            return _answer(path, entry, db, rollout=rollout, areas=areas, location=location)
        except (OSError, RuntimeError, ValueError, sqlite3.Error) as error:
            return READBACK_FAILED.format(entry=entry, error=error)
    finally:
        db.close()


class KeepFileTool(Tool):
    """Mark a file or folder Keep, so cleanup leaves it for its Keep period.

    Registered beside the artifact tools with the file tools' own workspace and
    allowed directory, so the write boundary it applies is exactly theirs.
    """

    #: Every refusal here names what to do instead, so no generic hint is added.
    self_describing_errors = True

    def __init__(self, workspace: Path | None = None, allowed_dir: Path | None = None):
        self._workspace = workspace
        self._allowed_dir = allowed_dir

    @property
    def name(self) -> str:
        return "keep_file"

    @property
    def description(self) -> str:
        return (
            "Keep a file or folder from cleanup. You can keep your own work, a direct "
            "worker's work in the same project or workspace, and work a cleanup note warns you "
            "about. Shared working folders require write access. Keeping anything inside a folder "
            "keeps the whole top-level entry. "
            "For example, working/trip/notes keeps working/trip, and scratch/trip/notes keeps "
            "scratch/trip. Check the returned entry and leave_date. Cleanup can remove the entry "
            "90 days after its last change or Keep, whichever is later."
        )

    @property
    def parameters(self) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": "File or folder, absolute or relative to the current working directory.",
                },
            },
            "required": ["path"],
        }

    async def execute(self, path: str, **kwargs: Any) -> str:
        from infra.db_async import run_in_db

        return await run_in_db(
            keep_file, path,
            workspace=self._workspace, allowed_dir=self._allowed_dir,
            thread_id=kwargs.get("_thread_id"),
        )