"""The owners a first comment recorded on a file the owner rule does not allow, and the one-time fix.

A comment on an instruction or standards file the registry had never seen registered that file to
the commenting thread, so an agent that only commented could own a file every agent in the scope
loads. That path now asks :func:`registry.instruction_owners.ensure_owner` first. Rows earlier
builds made still exist on dev installs, and this pass moves each one to the owner the rule names,
once per install.

A file moves only when all of these hold: it is on disk and the rule classifies it as an
instruction or standards file; its recorded owner is an agent the rule does not allow; the
ownership has the bug's own history (:func:`_began_as_a_first_claim`); and the rule has a default
owner to give it to, which a file in a missing agent's folder does not.

The pass moves real ownership once, so any history it does not recognise moves nothing: an owner
from before the rule, one the person chose, one an agent or a lead handed over, a migration's.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from loguru import logger

from registry.instruction_owner_rows import FIRST_POSSIBLE

_MARKER = "artifact_pane:instruction_owner_corrections"
_TRIGGER = "instruction_owner_corrections"

#: What a thread's end records when it hands its files on (``registry.ownership.rehome_on_thread_end``).
_THREAD_ENDED = "thread_lifecycle"

# Every event that changed the file's owner, newest first. A registration that keeps the owner (the
# owner writing again, another thread subscribing) names that owner as both old and new and at the
# current time, so it says nothing about when or how the ownership began and is left out.
_OWNER_CHANGES = """
    SELECT e.event_type, e.authority, e.created_at, e.old_owner_thread_id, e.new_owner_thread_id
      FROM artifact_registration_events AS e
     WHERE e.artifact_id = ? AND e.old_owner_thread_id IS NOT e.new_owner_thread_id
     ORDER BY e.created_at DESC, e.rowid DESC"""


def _began_as_a_first_claim(artifact_id: str, owner: str, floor: str, *, db) -> bool:
    """Whether ``owner`` holds the file through a first claim made at or after ``floor``.

    Walks the owner changes back from ``owner``. A registration of a file nobody owned is the claim:
    the answer is whether any build with the bug could have made it. A thread's end handing the file
    on is followed back to the owner it came from, because a commenting worker's row travels that
    way. Any other change of owner, a change that does not lead to ``owner``, and no change at all
    answer no.
    """
    held_by = owner
    for event in db.execute(_OWNER_CHANGES, (artifact_id,)).fetchall():
        previous = event["old_owner_thread_id"]
        if event["new_owner_thread_id"] != held_by:
            return False
        if event["event_type"] == "registered" and previous is None:
            return str(event["created_at"]) >= floor
        if event["event_type"] != "ownership_rehomed" or event["authority"] != _THREAD_ENDED or previous is None:
            return False
        held_by = str(previous)
    return False


@dataclass(frozen=True, slots=True)
class Correction:
    """One file whose recorded owner the rule does not allow, and who may own it instead."""

    artifact_id: str
    path: str
    old_owner: str
    new_owner: str


def corrections(workspace: str | Path, *, db, since: str | None = None) -> list[Correction]:
    """The files to move, worked out before any write is opened. Read only.

    A standards file's workflow is read from disk here, so no caller runs this inside a write
    transaction. ``since`` bounds how old an ownership may be; the default is
    :data:`FIRST_POSSIBLE`. Raises while a project's folder doesn't resolve: the pass runs once, so
    finishing without that project's files would leave them uncorrected for good.
    """
    from registry.document_supervisor import owner_kind
    from registry.instruction_owners import _instruction_files, agent_owners, classify, default_owner
    from registry.service import find_file_identity
    from registry.shared_principals import artifact_owner

    floor = since or FIRST_POSSIBLE
    found: list[Correction] = []
    paths, left_out = _instruction_files(workspace, db=db)
    if left_out:
        raise ValueError(f"projects whose folder doesn't resolve: {left_out}")
    for path in paths:
        file = classify(path, workspace=workspace, db=db)
        identity = find_file_identity(str(path), db=db)
        if file is None or identity is None or not file.path.is_file() or file.path.is_symlink():
            continue
        owner = artifact_owner(str(identity["id"]), db=db)
        allowed = agent_owners(file, db=db)
        if owner_kind(owner) != "agent" or not allowed or owner in allowed:
            continue
        if not _began_as_a_first_claim(str(identity["id"]), str(owner), floor, db=db):
            continue
        new_owner = default_owner(file, db=db)
        if new_owner is not None:
            found.append(Correction(str(identity["id"]), str(path), str(owner), new_owner))
    return found


def apply_corrections(workspace: str | Path, *, db) -> dict[str, int]:
    """Move each file :func:`corrections` found to the owner the rule names; the count per new owner."""
    from infra.database import write_transaction
    from registry import models
    from registry.ownership import rehome_artifact

    found = corrections(workspace, db=db)  # reads skills from disk: outside the write
    moved: Counter[str] = Counter()
    with write_transaction(db, scope=_TRIGGER) as connection:
        for item in found:
            try:
                identity = models.get_artifact(item.artifact_id, db=connection)
                rehome_artifact(
                    integration=str(identity["integration"]), type=str(identity["type"]),
                    external_id=str(identity["external_id"]), new_owner_thread_id=item.new_owner,
                    actor_thread_id=None, authority="system", reason=_TRIGGER, source_path=item.path,
                    db=connection, show_to_new_owner=False,
                )
            except Exception:  # noqa: BLE001 - one file's failure is logged and the rest still move
                logger.exception("instruction owner correction failed for {}", item.path)
                continue
            moved[item.new_owner] += 1
    return {owner: count for owner, count in moved.items() if count}


def run_startup_backfill(workspace: str | Path, log) -> None:
    """Run the pass once per install and log what it moved in one line."""
    from registry import startup_backfill

    def move(db) -> dict[str, int]:
        moved = apply_corrections(workspace, db=db)
        log.info("instruction owner corrections: {} moved", sum(moved.values()))
        return moved

    startup_backfill.run_once(_MARKER, "instruction owner corrections", move)
