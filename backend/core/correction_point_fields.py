"""What an agent says about one point of a correction: what went wrong, the tasks, the instruction file.

Each reader returns the value to store or refuses in words the agent can act on. A chat that
started before these fields existed still holds a tool list without them, so the refusal for a
missing ``went_wrong`` has to be enough to send the call again.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

from core.correction_point_facts import over_size

WENT_WRONG_TIERS = ("note", "miss", "serious")
TRIAGE_TOO_LONG = "Name fewer tasks in about, or shorten went_wrong, and call again."


def read_said(
    db: sqlite3.Connection, thread_id: str, tier: str, went_wrong: object, about: object,
) -> dict[str, Any]:
    """The two fields a sorted point stores beside its tier."""
    return {"went_wrong": _went_wrong(tier, went_wrong), "about": _about(db, thread_id, about)}


def _went_wrong(tier: str, value: object) -> str | None:
    """The sentence on what went wrong: owed for a note, miss or serious, optional for an instruction."""
    if value is not None and not isinstance(value, str):
        raise ValueError("went_wrong must be one sentence of text")
    sentence = (value or "").strip()
    if not sentence and tier in WENT_WRONG_TIERS:
        raise ValueError(
            f"went_wrong is required for tier {tier}; nothing was recorded. Call again with the same fields "
            "plus went_wrong: the call you made that went wrong, in one sentence, naming no person or "
            "organization. If you can't tell which call, say what came out wrong and that you can't tell. "
            "Send went_wrong even if your copy of this tool doesn't list it."
        )
    return sentence or None


def _about(db: sqlite3.Connection, thread_id: str, value: object) -> list[dict[str, str]]:
    """The tasks a point is about, each one the agent can read; empty when it could not tell."""
    from infra.outcome_event_attributes import MAX_ATTRIBUTES_BYTES

    if value is None:
        return []
    if not isinstance(value, list) or not all(_names_task(entry) for entry in value):
        raise ValueError("about must be a list of tasks, each with task_id and, when known, step_id")
    # The caller holds the write lock, so a list no record can hold is refused before its tasks are looked up.
    if len(json.dumps(value, separators=(",", ":")).encode("utf-8")) > MAX_ATTRIBUTES_BYTES:
        raise ValueError(over_size("triage", TRIAGE_TOO_LONG))
    for entry in value:
        task_id, step_id = entry["task_id"], entry.get("step_id")
        if not _readable_work(db, thread_id, task_id):
            raise ValueError(
                f"about names {task_id}, which is not a task or a workflow run in a plan you can read; nothing "
                "was recorded. Check the id and call again. If you can't tell which task, leave it out."
            )
        run_id = _run_above(db, task_id)
        if run_id is not None:
            raise ValueError(
                f"about names {task_id} as a task, but it is part of the workflow run {run_id}; nothing was "
                f"recorded. Give task_id {run_id}, add step_id {task_id} only if you can tell the wrong call was "
                "made there, and call again."
            )
        if step_id is not None and not _is_under(db, step_id, task_id):
            raise ValueError(
                f"about names step {step_id}, which is not part of {task_id}; nothing was recorded. step_id is the "
                "step's own id in the plan, not its name, and only a workflow run has steps. Check both ids, or "
                "leave step_id out if you can't tell which step, and call again."
            )
    return value


def _names_task(entry: object) -> bool:
    return (
        isinstance(entry, dict) and "task_id" in entry and entry.keys() <= {"task_id", "step_id"}
        and all(isinstance(value, str) and value for value in entry.values())
    )


def _readable_work(db: sqlite3.Connection, thread_id: str, node_id: str) -> bool:
    """Whether a node is a task or a workflow run in a plan this thread may read.

    An unknown node and one in a plan it may not read get one answer, so a refusal never says which.
    """
    from plans.public import PlanActor, authorize_thread_owner, node_owner_thread

    owner = node_owner_thread(node_id, db=db)
    if owner is None:
        return False
    caller = db.execute("SELECT user_id,project_id FROM threads WHERE id=?", (thread_id,)).fetchone()
    try:
        authorize_thread_owner(db, owner, PlanActor(thread_id, caller["user_id"], caller["project_id"]))
    except PermissionError:
        return False
    node = db.execute("SELECT kind,workflow_ref FROM plan_nodes WHERE id=?", (node_id,)).fetchone()
    return node["kind"] == "task" or node["workflow_ref"] is not None


def _run_above(db: sqlite3.Connection, node_id: str) -> str | None:
    """The workflow run a node is part of; None for a run itself and for work outside runs.

    A nested run is part of its outer run, as in ``plans.workflow_fields.reader_titles``. Refusing a part
    named as the task keeps one form for a run's work, and keeps a step from being recorded by an agent
    that never said it could tell which.
    """
    row = db.execute(
        "WITH RECURSIVE up(id,parent_id,is_run) AS ("
        " SELECT id,parent_id,kind='phase' AND workflow_ref IS NOT NULL AND workflow_step IS NULL"
        "  FROM plan_nodes WHERE id=?"
        " UNION SELECT n.id,n.parent_id,n.kind='phase' AND n.workflow_ref IS NOT NULL AND n.workflow_step IS NULL"
        "  FROM plan_nodes n JOIN up ON n.id=up.parent_id WHERE NOT up.is_run"
        ") SELECT id FROM up WHERE is_run AND id<>?",
        (node_id, node_id),
    ).fetchone()
    return None if row is None else str(row["id"])


def _is_under(db: sqlite3.Connection, step_id: str, task_id: str) -> bool:
    """Whether a step sits below a run, at any depth, archived work included."""
    return db.execute(
        "WITH RECURSIVE up(id) AS ("
        " SELECT parent_id FROM plan_nodes WHERE id=?"
        " UNION SELECT n.parent_id FROM plan_nodes n JOIN up ON n.id=up.id"
        ") SELECT 1 FROM up WHERE id=?",
        (step_id, task_id),
    ).fetchone() is not None


def read_instruction_file(db: sqlite3.Connection, thread_id: str, value: object) -> str | None:
    """The stored path of the file the instruction went into: one that exists and the agent may read.

    A relative path is read against the agent's project, then the workspace, as ``place`` reads one.
    """
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise ValueError("instruction_file must be a non-empty path when supplied")
    from core.placement_receipt import destination_candidates
    from infra.config import WORKSPACE
    from tools.filesystem_gate import canonical_target_path

    for candidate in destination_candidates(db, thread_id, value.strip(), Path(WORKSPACE).resolve()):
        if _readable_file(db, thread_id, candidate):
            return canonical_target_path(str(candidate), workspace=WORKSPACE)
    raise ValueError(
        f"instruction_file {value.strip()} is not a file you can read; nothing was recorded. Write the "
        "instruction first and give that file's path, or leave instruction_file out if you wrote none, and call again."
    )


def _readable_file(db: sqlite3.Connection, thread_id: str, path: Path) -> bool:
    from tools.filesystem_gate import resolve_path
    from tools.project_fence import fence_for_thread

    try:
        return resolve_path(str(path), thread_id=thread_id, fence=fence_for_thread(thread_id, db=db)).is_file()
    except OSError:  # the gate's own refusal (PermissionError) and a missing file get one answer
        return False


def refuse_gone_document(db: sqlite3.Connection, subject_key: str) -> None:
    """Refuse a new fact about a comment whose document's file is gone."""
    from core.corrections_recording import COMMENT_SUBJECT_PREFIX
    from registry.retirement_state import retired_cause

    if not subject_key.startswith(COMMENT_SUBJECT_PREFIX):
        return
    comment = db.execute(
        "SELECT artifact_id FROM doc_comments WHERE id=?", (subject_key.removeprefix(COMMENT_SUBJECT_PREFIX),),
    ).fetchone()
    if comment is not None and retired_cause(comment["artifact_id"], db=db) == "file_gone":
        raise ValueError(
            "the document this correction was made on is gone, so nothing was recorded. "
            "There is nothing more to record for it."
        )
