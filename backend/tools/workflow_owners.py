"""Who owns each of an agent's effective workflow skills: the one rule measure_sync, script
schedules and the script runner share.

A workflow is usable only if it is among the agent's effective workflow skills. A thread-scope
skill (``.threads/<agent>/skills/...``) is owned by that thread, and an owner key naming another
thread is a conflict; any other scope's skill is owned by its ``workflow.owner`` key in
``corsia.yaml``, and with none it has no owner. Nothing is stored: the rule is read fresh each time.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from core.skill_scanning import WantedSkills
from core.skill_validation import validate_skill_file
from core.skills_registry import resolve_effective_skills
from core.workspace_layout import thread_tray_owners
from infra import config
from infra.measure_registry import WorkflowOwner, workflow_problem
from tools.workflow_task_fields import _workflow_version


def workflow_owners(
    thread_id: str, project_id: str | None, db: Any, wanted: WantedSkills | None = None,
) -> dict[str, WorkflowOwner]:
    """The agent's effective workflow skills, each with its owner under the rule above; only those ``wanted`` if given."""
    resolution = resolve_effective_skills(
        thread_id=thread_id, project_id=project_id, workspace=config.WORKSPACE, db=db, wanted=wanted)
    owners: dict[str, WorkflowOwner] = {}
    for skill in resolution.included:
        data = skill.corsia.get("workflow") if isinstance(skill.corsia, dict) else None
        if not isinstance(data, dict) or not (
            isinstance(data.get("steps"), list) or "result" in data or "worker" in data
        ):
            continue
        name = skill.name
        key = data.get("owner")
        key = str(key) if key not in (None, "") else None
        folder = Path(skill.path).parent
        if skill.scope == "thread":
            owners[name] = WorkflowOwner(folder, skill.scope_id, key if key not in (None, skill.scope_id) else None, skill)
        else:
            owners[name] = WorkflowOwner(folder, key, None, skill)
    return owners


def thread_workflow_owners(
    thread_id: str, db: Any, wanted: WantedSkills | None = None,
) -> dict[str, WorkflowOwner]:
    """:func:`workflow_owners` for a thread, reading its project from its row."""
    row = db.execute("SELECT project_id FROM threads WHERE id=?", (thread_id,)).fetchone()
    return workflow_owners(thread_id, row[0] if row else None, db, wanted)


def owner_still_named(entry: WorkflowOwner) -> bool:
    """Whether the skill ``entry`` was read from still has its name and its ``workflow.owner`` key.

    Reads that one skill's files, so a caller holding a lock can check an entry it read before. It is
    the scan's own read of the same path, so the two differ only when a file changed in between.
    """
    now = validate_skill_file(entry.skill.found_at)
    return now.ok and now.name == entry.skill.name and _owner_key(now.corsia) == _owner_key(entry.skill.corsia)


def _owner_key(corsia: Any) -> tuple[bool, str]:
    """Whether a skill's CORSIA data holds a workflow, and the owner key as text."""
    data = corsia.get("workflow") if isinstance(corsia, dict) else None
    return (True, str(data.get("owner") or "")) if isinstance(data, dict) else (False, "")


def workflow_stamp(
    thread_id: str, workflow: str, db: Any, owners: dict[str, WorkflowOwner] | None = None,
) -> tuple[str, str | None] | None:
    """The (workflow_ref, workflow_version) a run of ``thread_id`` stamps for ``workflow``.

    None when the agent no longer owns it; the version is None when Git can't name one. Reads
    Git, so run it off the database pool. Pass ``owners`` to stamp several refs from one owner map.
    """
    owners = owners if owners is not None else thread_workflow_owners(thread_id, db)
    if workflow_problem(owners, thread_id, workflow):
        return None
    return workflow, _workflow_version(owners[workflow].skill)


def script_workflow_stamp(
    script_path: str, registrant: str, project_id: str | None, db: Any,
) -> tuple[str, str, str | None] | None:
    """The (owner, workflow_ref, workflow_version) of the workflow whose folder holds a step's script.

    The scope's coordinator registers every step script, so the registrant doesn't say whose
    workflow it serves; the folder the pinned file is kept in does. A file in a thread's own folder
    is looked up among that thread's workflows, any other among the registrant's. None when no owned
    workflow holds it, it sits in more than one thread's folder, or the owner is outside the
    schedule's scope: registering pins the file, not the workflow's ``owner`` key, so the key can
    name only a thread of the registrant's user in ``project_id`` (None: the workspace, whose rows
    a project's agent would never read). ``script_path`` is the resolved path the registration
    pinned. Reads Git.
    """
    path = Path(script_path)
    trays = thread_tray_owners(path)
    if len(trays) > 1:
        return None
    owners = thread_workflow_owners(trays[0] if trays else registrant, db)
    for name, entry in owners.items():
        if entry.owner and path.is_relative_to(entry.skill_dir.resolve()) and not workflow_problem(owners, entry.owner, name):
            in_scope = db.execute(
                "SELECT 1 FROM threads o JOIN threads r ON r.user_id=o.user_id WHERE o.id=? AND r.id=? AND o.project_id IS ?",
                (entry.owner, registrant, project_id),
            ).fetchone()
            return (entry.owner, name, _workflow_version(entry.skill)) if in_scope else None
    return None
