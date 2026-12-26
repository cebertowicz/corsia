"""Whether the workspace's Git would keep the file a placement answer writes.

The save's gate settles an ignored write ``unplaced`` and clears its mark, so the
next checkpoint would pick the same entry for the same place again. Refused here
with the reason, the answer is corrected in the same pass.
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import suppress
from pathlib import Path
from typing import Any

from loguru import logger

from core.placement_answer import open_destination, thread_place
from core.placement_decide import (
    Decision,
    Destination,
    InvalidDecision,
    ThreadPlace,
    validate_decision,
)


def check_keepable(
    db: sqlite3.Connection, thread_id: str, params: dict[str, Any], *, operation: str,
) -> None:
    """Refuse now an answer whose file the workspace's Git ignores.

    Only an answer that would write is checked: proposal and stays write
    nothing there, and a ``duplicate_of`` the file already says, or a lesson
    already on its own line, settles ``already`` with no save. It asks Git, so
    it runs before the write transaction opens and off the database workers; a
    fault or a path outside the repository is only a warning, and the save's
    gate still guards the write.
    """
    from infra.config import WORKSPACE
    from infra.continuity_store import ContinuityError
    from infra.guidance_git import GitFault, workspace_repository
    from infra.history_ignore import ignored

    try:
        decision = validate_decision(params.get("placement"))
        place = thread_place(db, thread_id)
        destination = open_destination(db, place, decision)
    except InvalidDecision:
        return  # a malformed answer goes back through ``stage``'s own report
    entry_id = int(params["entry_id"])
    path, held = destination.path, False
    if decision.trial is not None:  # held with no usable name, it still writes its capture
        written = _trial_file(db, thread_id, entry_id, place, decision, destination)
        if written is None:
            return
        path, held = written
    if path is None:
        return  # proposal and stays carry no file to keep
    try:
        repo, _why = workspace_repository(Path(WORKSPACE))
        if repo is None:
            return  # no workspace repository is a different condition
        rel = path.resolve(strict=False).relative_to(repo).as_posix()
        if not ignored(repo, [rel]):
            return
    except (GitFault, ValueError) as exc:
        logger.warning(
            "placement.refusal skipped thread={} entry={} destination={} reason={}: {}",
            thread_id, entry_id, path,
            "git-failed" if isinstance(exc, GitFault) else "outside-repository", exc)
        return
    if decision.trial is None and destination.kind in ("context", "skill", "reference"):
        from core.placement_plan import ALREADY, commit_plan

        with suppress(OSError, ValueError):  # a file that can't be read says nothing yet
            if commit_plan(place, decision, destination, None) == ALREADY:
                return  # the file already says the lesson: it settles already
    logger.info("placement.refusal thread={} entry={} destination={} reason=ignored",
                thread_id, entry_id, rel)
    if held:  # its file does not depend on the destination, so another one is no way out
        raise ContinuityError(
            f"{rel} is ignored by Git, so a trial held there would not be kept. "
            f"Answer entry {entry_id} another way."
        )
    raise ContinuityError(
        f"{rel} is ignored by Git, so a lesson saved there would not be kept. "
        f"Call {operation} again for entry {entry_id} with another destination."
    )


def _trial_file(
    db: sqlite3.Connection, thread_id: str, entry_id: int, place: ThreadPlace,
    decision: Decision, destination: Destination,
) -> tuple[Path | None, bool] | None:
    """The file a trial answer writes and whether it is held; None when ``stage`` refuses it.

    An activating trial writes its skill; a held one is captured to its own
    file in the thread's folder. ``admit`` is the worker's own check and only reads.
    """
    from core.lesson_admission import admit
    from core.lesson_files import capture_path
    from core.lesson_trial_targeting import TrialRefused

    row = db.execute(
        "SELECT history_epoch,revision,body FROM continuity_entries"
        " WHERE thread_id=? AND entry_id=? AND state='active'",
        (thread_id, entry_id),
    ).fetchone()
    if row is None or place.tray is None:
        return None
    entry = {"entry_id": entry_id, "history_epoch": int(row["history_epoch"]),
             "revision": int(row["revision"]), "body": json.loads(str(row["body"]))}
    try:
        admission = admit(db, thread_id, entry, place, decision, destination)
    except TrialRefused:
        return None
    if admission.hold is not None:
        return capture_path(place.tray, admission.capture_id), True
    return admission.destination_path or destination.path, False
