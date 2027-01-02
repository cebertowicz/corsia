"""Who may own a scope's instruction and standards files, and who gets one that has no owner.

The files, by where they sit under a scope root (the workspace or a project):

- shared instruction files: ``context/*.md``, ``context/roles/<role>/*.md`` and, for the
  workspace, any file on its configured bootloader list;
- shared standards files: ``shared/standards/<workflow_ref>.md``;
- an agent's own files: ``.threads/<id>/context/*.md`` and ``.threads/<id>/shared/standards/*.md``.

An allowed owner is the person, or one of the file's agent owners (:func:`agent_owners`, the one
statement of the rule):

- a shared instruction file, or a standards file whose workflow has no owner: the scope's lead
  (the CORSIA agent for the workspace; for a project its conductor, then ``project:<id>`` whether
  or not a conductor is set);
- a standards file whose workflow has an owner: that owner;
- an agent's own file: that agent (then, for its own standards file, the workflow's owner).

A file with no owner row gets the first of its agent owners, so the default is always an allowed
owner. A standards file's workflow is read one way, as the lead of the file's own scope resolves
it (:func:`workflow_owner`), whoever asks. Ordinary shared documents are none of these.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from loguru import logger

from infra.conductor import WORKSPACE_SCOPE, get_scope_coordinator
from registry.shared_principals import UI_PRINCIPAL, artifact_owner, project_folders

_CONTEXT = "context"
_ROLES = "roles"
_THREADS = ".threads"
_STANDARDS = ("shared", "standards")
_SUFFIX = ".md"
_DEFAULT_OWNER = "instruction_default_owner"
#: The folders under a scope root (or an agent's ``.threads/<id>``) that hold these files.
INSTRUCTION_FOLDERS = (Path(_CONTEXT), Path(*_STANDARDS))


@dataclass(frozen=True, slots=True)
class InstructionFile:
    """One instruction or standards file and the scope whose rule it follows."""

    path: Path
    #: ``workspace``, ``project`` or ``agent`` (the same names as ``core.step_standards.SCOPES``).
    scope: str
    #: The workspace scope id, the project id, or the agent's thread id.
    scope_id: str
    #: The project holding the file (an agent's own file included), or None for the workspace.
    project_id: str | None = None
    #: The workflow a standards file belongs to; None for an instruction file.
    workflow_ref: str | None = None


def instruction_shape(relative: tuple[str, ...]) -> tuple[str, str | None, str | None] | None:
    """``(kind, agent_id, workflow_ref)`` for a scope-relative path, or None when its place makes it neither."""
    from core.role_context_sources import ROLE_ORDER

    agent = None
    if len(relative) > 2 and relative[0] == _THREADS:
        agent, relative = relative[1], relative[2:]
    if not relative or not relative[-1].endswith(_SUFFIX):
        return None
    if len(relative) == 2 and relative[0] == _CONTEXT:
        return "instruction", agent, None
    if agent is None and len(relative) == 4 and relative[:2] == (_CONTEXT, _ROLES) and relative[2] in ROLE_ORDER:
        return "instruction", None, None
    if len(relative) == 3 and relative[:2] == _STANDARDS:
        return "standards", agent, relative[2][: -len(_SUFFIX)]
    return None


def _configured_for_workspace(path: Path, workspace: Path, db) -> bool:
    from core.workspace_context_sources import workspace_context_configured_files, workspace_context_path

    return any(
        workspace_context_path(workspace, name) == path
        for name in workspace_context_configured_files(db=db, workspace=workspace)
    )


def classify(path: str | Path, *, workspace: str | Path, db) -> InstructionFile | None:
    """The instruction or standards file at ``path``, or None for an ordinary document."""
    from registry.shared_principals import document_project

    resolved = Path(path).expanduser().resolve(strict=False)
    workspace_root = Path(workspace).expanduser().resolve(strict=False)
    root, project_id = document_project(resolved, workspace=workspace_root, db=db)
    try:
        relative = resolved.relative_to(root).parts
    except ValueError:
        relative = ()
    shape = instruction_shape(relative) if relative else None
    if shape is None:
        if project_id is None and _configured_for_workspace(resolved, workspace_root, db):
            return InstructionFile(resolved, "workspace", WORKSPACE_SCOPE)
        return None
    _kind, agent, ref = shape
    if agent is not None:
        return InstructionFile(resolved, "agent", agent, project_id, ref)
    if project_id is not None:
        return InstructionFile(resolved, "project", project_id, project_id, ref)
    return InstructionFile(resolved, "workspace", WORKSPACE_SCOPE, None, ref)


def scope_lead(file: InstructionFile, *, db) -> str | None:
    """The agent that leads the file's scope: the CORSIA agent, the project's conductor, or the agent itself."""
    if file.scope == "agent":
        return file.scope_id
    return get_scope_coordinator(file.scope_id, db=db)


def workflow_owner(file: InstructionFile, *, db, workflows: Callable | None = None) -> str | None:
    """The owner of a standards file's workflow, as the scope's lead resolves its workflows; None when none.

    The only read of a workflow's owner for these files: an ownership change, the start pass and
    step-standards delivery all get this answer for the same file. It resolves the lead's skills from
    disk, so none runs it in a write transaction, unless the caller passes ``workflows``: called with
    the lead and the workflow's name, it answers that ``WorkflowOwner``, or None, from an earlier read.
    """
    if file.workflow_ref is None or (lead := scope_lead(file, db=db)) is None:
        return None
    from tools.workflow_owners import thread_workflow_owners

    entry = workflows(lead, file.workflow_ref) if workflows else thread_workflow_owners(lead, db).get(file.workflow_ref)
    return None if entry is None else entry.owner


def agent_owners(file: InstructionFile, *, db) -> tuple[str, ...]:
    """Every owner the file may have besides the person, the default owner first.

    Empty only for a workspace file while the workspace has no CORSIA agent.
    """
    return _agent_owners(file, workflow_owner(file, db=db), db=db)


def _agent_owners(file: InstructionFile, named: str | None, *, db) -> tuple[str, ...]:
    """:func:`agent_owners` for a caller that also needs ``named``, the workflow's owner it read."""
    if file.scope == "agent":  # its own files are its own; its own standards also its workflow's owner's
        return (file.scope_id, *([named] if named and named != file.scope_id else []))
    if named:
        return (named,)
    lead = scope_lead(file, db=db)
    owners = [lead] if lead else []
    if file.scope == "project":
        from registry import models

        owners.append(models.project_sentinel(file.scope_id))
    return tuple(owners)


def owner_agents_at(path: str | Path | None, *, workspace: str | Path, db) -> tuple[str, ...] | None:
    """The agents the owner picker offers for the document at ``path``; None when any agent may own it.

    Reads a standards file's workflow from disk, so no caller asks inside a write transaction.
    """
    return check_owner_change(path, None, workspace=workspace, db=db).owners


def is_allowed_owner(owner: str | None, file: InstructionFile, *, db, workflows: Callable | None = None) -> bool:
    """Whether ``owner`` (a recorded owner, or None) may own the file; ``workflows`` as :func:`workflow_owner`."""
    if owner is None:
        return False
    return owner == UI_PRINCIPAL or owner in _agent_owners(file, workflow_owner(file, db=db, workflows=workflows), db=db)


def default_owner(file: InstructionFile, *, db) -> str | None:
    """The owner the rule gives a file by default; None when there is nobody to give it to.

    That is a workspace with no CORSIA agent yet, or a file in the folder of an agent with no
    thread row: recording that missing thread as owner leaves a document no one can open.
    """
    if file.scope == "agent" and db.execute("SELECT 1 FROM threads WHERE id=?", (file.scope_id,)).fetchone() is None:
        return None
    return next(iter(agent_owners(file, db=db)), None)


def recorded_owner(path: str | Path, *, db) -> str | None:
    """The file's active owner principal, or None when it has no owner row."""
    from registry import service

    identity = service.find_file_identity(str(path), db=db)
    return None if identity is None else artifact_owner(str(identity["id"]), db=db)


def ensure_owner(path: str | Path, *, workspace: str | Path, db, owner: str | None = None) -> str | None:
    """Register ``owner`` (default: :func:`default_owner`) for an instruction file that has no owner.

    Who gets a default is :func:`default_owner`'s rule. Returns the owner registered, or None when
    the file already had one, is an ordinary document, or has nobody to give it to. A caller that
    names ``owner`` is not judged by that rule. A registration failure raises: the caller decides.

    Recording who answers for a file changes no file list, the same way the shared-folder
    assignment does it (``shared_ownership_assignment.apply_shared_ownership``): a file the
    registry has never seen is registered and its new row taken straight out of the list; a file
    it knows but nobody owns (a released one: a plain write leaves that unowned) is handed to the
    owner without being shown to them. A row a list already showed stays as it was.
    """
    from infra.database import write_transaction
    from registry import node_retirement, service
    from registry.ownership import rehome_artifact

    file = classify(path, workspace=workspace, db=db)
    if file is None or not file.path.is_file() or file.path.is_symlink():
        return None
    if recorded_owner(file.path, db=db) is not None:
        return None
    chosen = owner or default_owner(file, db=db)
    if chosen is None:
        return None
    with write_transaction(db, scope=_DEFAULT_OWNER) as tx:
        artifact = service.find_file_identity(str(file.path), db=tx)
        if artifact is None:
            artifact = service.register_write_strict(chosen, str(file.path), db=tx)
            node_retirement.retire_ownership_row(
                tx, artifact_id=str(artifact["id"]), thread_id=chosen, trigger=_DEFAULT_OWNER,
            )
        if artifact_owner(str(artifact["id"]), db=tx) is None:
            rehome_artifact(
                integration=str(artifact["integration"]), type=str(artifact["type"]),
                external_id=str(artifact["external_id"]), new_owner_thread_id=chosen,
                actor_thread_id=None, authority="system", reason=_DEFAULT_OWNER,
                source_path=str(file.path), db=tx, show_to_new_owner=False,
            )
    return chosen


def _candidates(root: Path) -> list[Path]:
    from core.role_context_sources import ROLE_ORDER

    found = [*root.glob("context/*.md"), *root.glob("shared/standards/*.md")]
    for role in ROLE_ORDER:
        found.extend(root.glob(f"context/roles/{role}/*.md"))
    threads = root / _THREADS
    if threads.is_dir():
        found.extend(threads.glob("*/context/*.md"))
        found.extend(threads.glob("*/shared/standards/*.md"))
    return sorted(found)


def _instruction_files(workspace: str | Path, *, db) -> tuple[list[Path], dict[str, str]]:
    """Every instruction and standards file under the workspace and its projects, and why any project is left out.

    The one list the owner passes walk: :func:`assign_missing_owners` gives these their default and
    ``instruction_owner_corrections`` checks the owners these already have.
    """
    from core.workspace_context_sources import workspace_context_configured_files, workspace_context_path

    root = Path(workspace).expanduser().resolve(strict=False)
    paths = _candidates(root)
    paths.extend(workspace_context_path(root, name) for name in workspace_context_configured_files(db=db, workspace=root))
    projects, unresolved = project_folders(workspace=root, db=db)
    for project_root, _project_id in projects:
        paths.extend(_candidates(project_root.resolve(strict=False)))
    return list(dict.fromkeys(paths)), unresolved


def assign_missing_owners(workspace: str | Path, *, db) -> tuple[int, int]:
    """Give every ownerless instruction and standards file its default owner; ``(registered, failed)``.

    Runs at every start, so files from a creation route that registers nothing, and files on an
    install upgraded from before this rule, are owned by the time they load. Which files may get a
    default is :func:`ensure_owner`'s rule, and which files it looks at is :func:`_instruction_files`;
    this only walks them. Each failure is logged and the rest carry on; the next start tries again.
    """
    root = Path(workspace).expanduser().resolve(strict=False)
    registered = failed = 0
    paths, left_out = _instruction_files(workspace, db=db)
    if left_out:
        logger.warning("instruction file owners: projects left out until the next start: {}", left_out)
    for path in paths:
        try:
            if ensure_owner(path, workspace=root, db=db) is not None:
                registered += 1
        except Exception:  # noqa: BLE001 - one file's failure is logged and retried at the next start
            failed += 1
            logger.exception("instruction file default owner failed for {}; retrying at the next start", path)
    return registered, failed


def principal_label(principal: str | None, *, db) -> str:
    """How a refusal or notice names an owner: an agent's title, the person, or a project."""
    from registry import models

    if principal is None:
        return "nobody"
    if principal == UI_PRINCIPAL:
        return "the person"
    if principal.startswith(models.project_sentinel("")):
        return scope_label("project", principal.removeprefix(models.project_sentinel("")), db=db)
    row = db.execute("SELECT title FROM threads WHERE id=?", (principal,)).fetchone()
    return str(row["title"]) if row is not None and row["title"] else principal


def scope_label(scope: str, scope_id: str, *, db) -> str:
    """``this workspace``, or ``the <name> project``."""
    if scope != "project":
        return "this workspace"
    row = db.execute("SELECT name FROM projects WHERE id=?", (scope_id,)).fetchone()
    return f"the {row['name'] if row is not None else scope_id} project"


def display_path(file: InstructionFile, *, workspace: str | Path, db) -> str:
    """The file's path relative to the scope that holds it, as refusals and notices show it."""
    from registry.shared_principals import document_project, scope_relative

    root, _project = document_project(file.path, workspace=Path(workspace), db=db)
    return scope_relative(file.path, root.resolve(strict=False))


@dataclass(frozen=True, slots=True)
class OwnerChangeCheck:
    """Whether one file, at the path it had when checked, may go to a new owner."""

    path: str | None
    refusal: str | None
    #: The agents the file may have besides the person, the default first; None when any agent may own it.
    owners: tuple[str, ...] | None = None

    def moved(self, path: str | Path | None) -> bool:
        """Whether the file is no longer where it was judged; ask inside the write transaction."""
        return (str(path) if path else None) != self.path


def _person_refusal(owners: tuple[str, ...], *, db) -> str:
    """The owner picker's sentence: the agents the person may pick by their titles, or that only they may own it."""
    from registry import models
    from registry.document_supervisor import PERSON_ONLY_OWNER_REFUSAL, PERSON_OWNER_REFUSAL

    agents = [principal_label(owner, db=db) for owner in owners if not owner.startswith(models.project_sentinel(""))]
    return PERSON_OWNER_REFUSAL.format(agents=" or ".join(agents)) if agents else PERSON_ONLY_OWNER_REFUSAL


def check_owner_change(
    path: str | Path | None, new_owner: str | None, *, workspace: str | Path, db, to_person: bool = False,
    workflows: Callable | None = None,
) -> OwnerChangeCheck:
    """Judge giving the file at ``path`` to ``new_owner``; the refusal is None when it is allowed.

    The ownership tool, the rehome API and the owner picker all ask this, each before its write
    transaction (a standards file's workflow is resolved from disk). The tool and the rehome API
    name a document by its place, so one that moved since is not found there; the owner picker
    names it by id, so it asks the result inside the transaction whether the file moved.
    ``to_person`` words the owner picker's refusal; ``workflows`` as :func:`workflow_owner`. The result
    carries the file's allowed agents (``owners``), read once for both; ``new_owner`` None judges nothing.
    """
    from registry.document_supervisor import (
        AGENT_FILE_REFUSAL, INSTRUCTION_FILE_NO_LEAD_REFUSAL, INSTRUCTION_FILE_REFUSAL, STANDARDS_FILE_REFUSAL)

    judged = str(path) if path else None
    file = classify(path, workspace=workspace, db=db) if path else None
    if file is None:
        return OwnerChangeCheck(judged, None)
    owners = _agent_owners(file, named := workflow_owner(file, db=db, workflows=workflows), db=db)
    if new_owner is None or new_owner == UI_PRINCIPAL or new_owner in owners:
        return OwnerChangeCheck(judged, None, owners)
    if to_person:
        return OwnerChangeCheck(judged, _person_refusal(owners, db=db), owners)
    shown = display_path(file, workspace=workspace, db=db)
    if file.scope == "agent":
        refusal = AGENT_FILE_REFUSAL.format(path=shown, agent=principal_label(file.scope_id, db=db))
    elif named:
        refusal = STANDARDS_FILE_REFUSAL.format(
            path=shown, workflow_ref=file.workflow_ref, workflow_owner=principal_label(named, db=db))
    else:
        scope, lead = scope_label(file.scope, file.scope_id, db=db), _agent_label(owners, db=db)
        refusal = (INSTRUCTION_FILE_REFUSAL.format(path=shown, scope=scope, lead=lead) if lead else
                   INSTRUCTION_FILE_NO_LEAD_REFUSAL.format(path=shown, scope=scope))
    return OwnerChangeCheck(judged, refusal, owners)


def _agent_label(owners: tuple[str, ...], *, db) -> str | None:
    """The first allowed owner that is an agent, by its title; None when no agent may own the file."""
    from registry import models

    agent = next((owner for owner in owners if not owner.startswith(models.project_sentinel(""))), None)
    return None if agent is None else principal_label(agent, db=db)


def unchosen_owner_refusal(
    path: str | Path | None, what: str, *, owners: tuple[str, ...], workspace: str | Path, db,
) -> str | None:
    """The sentence refusing ``what`` for a shared `context/` or `shared/standards/` file, or None for any other file.

    The caller decides when the act lacks the owner's choice. An agent's own files are never refused.
    ``owners`` is the file's allowed agents as ``check_owner_change`` read them, so the workflow is read once.
    """
    from registry.document_supervisor import UNCHOSEN_OWNER_NO_LEAD_REFUSAL, UNCHOSEN_OWNER_REFUSAL

    file = classify(path, workspace=workspace, db=db) if path else None
    if file is None or file.scope == "agent":
        return None
    shown, who = display_path(file, workspace=workspace, db=db), _agent_label(owners, db=db)
    if who is None:
        return UNCHOSEN_OWNER_NO_LEAD_REFUSAL.format(path=shown, what=what)
    return UNCHOSEN_OWNER_REFUSAL.format(path=shown, what=what, who=who)
