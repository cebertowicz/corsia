"""Who may own a scope's instruction and standards files, and who gets one that has no owner.

The files, by where they sit under a scope root (the workspace or a project):

- shared instruction files: ``context/*.md``, ``context/roles/<role>/*.md`` and, for the
  workspace, any file on its configured bootloader list;
- shared standards files: ``shared/standards/<workflow_ref>.md``;
- an agent's own files: ``.threads/<id>/context/*.md`` and ``.threads/<id>/shared/standards/*.md``.

An allowed owner is the person, or:

- a shared instruction file, or a standards file whose workflow has no owner: the scope's lead
  (the CORSIA agent for the workspace; for a project its conductor, or ``project:<id>`` whether
  or not a conductor is set);
- a standards file whose workflow has an owner: that owner;
- an agent's own file: that agent (and, for its own standards file, the workflow's owner).

A file with no owner row gets the scope's lead (``project:<id>`` when a project has no
conductor) or, in an agent's folder, the agent. Ordinary shared documents are none of these.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from loguru import logger

from infra.conductor import WORKSPACE_SCOPE, get_scope_coordinator
from registry.shared_principals import UI_PRINCIPAL, artifact_owner

_CONTEXT = "context"
_ROLES = "roles"
_THREADS = ".threads"
_STANDARDS = ("shared", "standards")
_SUFFIX = ".md"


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


def _shape(relative: tuple[str, ...]) -> tuple[str, str | None, str | None] | None:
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
    shape = _shape(relative) if relative else None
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


def workflow_owner(file: InstructionFile, *, db) -> str | None:
    """The owner of a standards file's workflow, as the scope's lead resolves its workflows; None when none."""
    if file.workflow_ref is None:
        return None
    lead = scope_lead(file, db=db)
    if lead is None:
        return None
    from tools.workflow_owners import thread_workflow_owners

    entry = thread_workflow_owners(lead, db).get(file.workflow_ref)
    return None if entry is None else entry.owner


_UNREAD = object()


def allowed_owners(file: InstructionFile, *, db, workflow_owner_id: object = _UNREAD) -> frozenset[str]:
    """Every principal the file may be owned by. Pass ``workflow_owner_id`` when the caller already read it."""
    allowed = {UI_PRINCIPAL}
    owner = workflow_owner(file, db=db) if workflow_owner_id is _UNREAD else workflow_owner_id
    named = isinstance(owner, str) and bool(owner)
    if file.scope == "agent":  # its own files are its own; its own standards also its workflow's owner's
        return frozenset({*allowed, file.scope_id, *([owner] if file.workflow_ref is not None and named else [])})
    if file.workflow_ref is not None and named:
        return frozenset({*allowed, owner})
    lead = scope_lead(file, db=db)
    if lead:
        allowed.add(lead)
    if file.scope == "project":
        from registry import models

        allowed.add(models.project_sentinel(file.scope_id))
    return frozenset(allowed)


def is_allowed_owner(owner: str | None, file: InstructionFile, *, db, workflow_owner_id: object = _UNREAD) -> bool:
    """Whether ``owner`` (a recorded owner, or None for none) may own the file."""
    return owner is not None and owner in allowed_owners(file, db=db, workflow_owner_id=workflow_owner_id)


def default_owner(file: InstructionFile, *, db) -> str | None:
    """The owner a file with no owner row gets; None when the workspace has no CORSIA agent yet."""
    lead = scope_lead(file, db=db)
    if lead is None and file.scope == "project":
        from registry import models

        return models.project_sentinel(file.scope_id)
    return lead


def recorded_owner(path: str | Path, *, db) -> str | None:
    """The file's active owner principal, or None when it has no owner row."""
    from registry import service

    identity = service.find_file_identity(str(path), db=db)
    return None if identity is None else artifact_owner(str(identity["id"]), db=db)


def ensure_owner(path: str | Path, *, workspace: str | Path, db, owner: str | None = None) -> str | None:
    """Register ``owner`` (default: :func:`default_owner`) for an instruction file that has no owner.

    Returns the owner registered, or None when the file already had one, is an ordinary document,
    or has nobody to give it to yet. A registration failure raises: the caller decides how it shows.
    """
    from infra.database import write_transaction
    from registry import service

    file = classify(path, workspace=workspace, db=db)
    if file is None or not file.path.is_file() or file.path.is_symlink():
        return None
    if recorded_owner(file.path, db=db) is not None:
        return None
    chosen = owner or default_owner(file, db=db)
    if chosen is None:
        return None
    with write_transaction(db, scope="instruction_default_owner") as tx:
        service.register_write_strict(chosen, str(file.path), db=tx)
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


def assign_missing_owners(workspace: str | Path, *, db) -> tuple[int, int]:
    """Give every ownerless instruction and standards file its default owner; ``(registered, failed)``.

    Runs at every start, so files from a creation route that registers nothing, and files on an
    install upgraded from before this rule, are owned by the time they load. A file in the folder
    of an agent with no thread row is left alone: nobody loads it. Each failure is logged and the
    rest carry on; the next start tries again.
    """
    from core.workspace_context_sources import workspace_context_configured_files, workspace_context_path
    from core.workspace_layout import resolve_project_root

    root = Path(workspace).expanduser().resolve(strict=False)
    paths = _candidates(root)
    paths.extend(workspace_context_path(root, name) for name in workspace_context_configured_files(db=db, workspace=root))
    for row in db.execute("SELECT id FROM projects").fetchall():
        project_root = resolve_project_root(root, str(row["id"]), db=db)
        if project_root is not None:
            paths.extend(_candidates(project_root.resolve(strict=False)))
    registered = failed = 0
    for path in dict.fromkeys(paths):
        try:
            file = classify(path, workspace=root, db=db)
            if file is None or (file.scope == "agent" and db.execute(
                "SELECT 1 FROM threads WHERE id=?", (file.scope_id,),
            ).fetchone() is None):
                continue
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


def owner_change_refusal(path: str | Path | None, new_owner: str | None, *, workspace: str | Path, db) -> str | None:
    """The sentence that refuses giving an instruction or standards file to ``new_owner``, or None when allowed.

    The ownership tool, the rehome API and the owner picker all ask this before changing an owner.
    """
    from registry.document_supervisor import AGENT_FILE_REFUSAL, INSTRUCTION_FILE_REFUSAL, STANDARDS_FILE_REFUSAL

    if not path or new_owner is None:
        return None
    file = classify(path, workspace=workspace, db=db)
    if file is None:
        return None
    named = workflow_owner(file, db=db)
    if is_allowed_owner(new_owner, file, db=db, workflow_owner_id=named):
        return None
    shown = display_path(file, workspace=workspace, db=db)
    if file.scope == "agent":
        return AGENT_FILE_REFUSAL.format(path=shown, agent=principal_label(file.scope_id, db=db))
    if file.workflow_ref is not None and named:
        return STANDARDS_FILE_REFUSAL.format(
            path=shown, workflow_ref=file.workflow_ref, workflow_owner=principal_label(named, db=db))
    lead = scope_lead(file, db=db) or default_owner(file, db=db)
    return INSTRUCTION_FILE_REFUSAL.format(
        path=shown, scope=scope_label(file.scope, file.scope_id, db=db), lead=principal_label(lead, db=db))
