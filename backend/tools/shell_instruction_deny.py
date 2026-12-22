"""Instruction files the protected shell cannot write.

Every-turn instructions live in a scope's ``context/`` and ``shared/standards/``
folders. Their owner is the person or the scope's lead, and file tools already refuse
anyone else. The shell is enforced by the renderers, so this inventory feeds both: the
Seatbelt profile and the Linux bind list. Folder denies cover the shared workspace
and project folders, files not yet made included, since a new ``context/*.md`` joins the
every-turn set by existing. The workspace's configured bootloader files are denied one
by one. An agent's own folders stay writable, except the single instruction files the
person owns inside them. Which paths are instruction files is read from
:mod:`registry.instruction_owners`, the file tools' own rule.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path

from infra.workspace_paths import WorkspaceReference
from tools.host_path_resolution import canonical, contains
from tools.sandbox_git import sandbox_any_case

_THREADS = ".threads"
SHELL_INSTRUCTION_GUIDANCE = (
    "A shell command cannot change this path: it is in a scope's instruction folder (context/ or "
    "shared/standards/) or is an instruction file the person owns. Change it with the file tools if "
    "you may edit it; if not, suggest the change on the file."
)


def person_owned_query() -> tuple[str, tuple[str, ...]]:
    """The one query for the person's registrations under agents' instruction folders, with its parameters."""
    from registry.identity_bridge import OWNER_REGISTRATION_STATES
    from registry.shared_principals import UI_PRINCIPAL

    marks = ",".join("?" for _ in OWNER_REGISTRATION_STATES)
    # CROSS JOIN starts at the person's registrations, which idx_artifact_registrations_thread serves.
    sql = (
        "SELECT i.external_id FROM artifact_registrations r "
        "CROSS JOIN artifact_identities i ON r.artifact_id = i.id "
        f"WHERE r.parent_thread_id = ? AND r.relationship_state IN ({marks}) "
        "AND i.integration = 'workspace' AND i.state = 'active' "
        "AND (i.external_id LIKE '%/.threads/%/context/%' "
        "OR i.external_id LIKE '%/.threads/%/shared/standards/%')"
    )
    return sql, (UI_PRINCIPAL, *OWNER_REGISTRATION_STATES)


def _person_owned_external_ids(db) -> list[str]:
    sql, params = person_owned_query()
    return [str(row["external_id"]) for row in db.execute(sql, params).fetchall()]


def _external_path(external_id: str, workspace: Path) -> Path | None:
    """Map a stored file identity, logical or absolute, to its path."""
    try:
        if external_id.startswith("workspace://"):
            return workspace.joinpath(*WorkspaceReference.parse(external_id).parts)
    except ValueError:
        return None
    path = Path(external_id)
    return path if path.is_absolute() else None


def _is_agent_instruction_file(path: Path, workspace: Path) -> bool:
    """Whether ``path`` is an agent's own instruction or standards file, by the file tools' rule."""
    from registry.instruction_owners import instruction_shape

    try:
        parts = path.relative_to(workspace).parts
    except ValueError:
        return False
    if _THREADS not in parts:
        return False
    shape = instruction_shape(parts[parts.index(_THREADS):])
    return shape is not None and shape[1] is not None


def ensure_instruction_folders(roots: tuple[Path, ...]) -> None:
    """Create each missing instruction folder whose scope root exists, so the shell can't make it first.

    A folder that can't be created is logged and skipped, never fatal: the shell runs as the same
    user, so it can't create that folder either, and one bad project must not stop every agent's
    shell. A folder whose scope root is itself missing is left alone; there is no scope to protect yet.
    """
    from registry.instruction_owners import INSTRUCTION_FOLDERS

    for root in roots:
        if root.exists():
            continue
        scope = next((root.parents[len(folder.parts) - 1] for folder in INSTRUCTION_FOLDERS
                      if root.parts[-len(folder.parts):] == folder.parts), None)
        if scope is None or not scope.is_dir():
            continue
        try:
            root.mkdir(parents=True, exist_ok=True)
        except OSError as error:
            logging.getLogger(__name__).warning(
                "instruction folder could not be created, left unbound: %s (%s)", root, error)


def instruction_deny_paths(workspace: Path, db) -> tuple[tuple[Path, ...], tuple[Path, ...]]:
    """Return (folders, files) the shell cannot write: shared folders, person-owned agent files.

    Folders come from the workspace root and each project folder, read as the project fence
    reads them (``project_row_folder``): a project whose folder does not resolve adds none,
    and never stops the shell. Files are the person's registrations under an agent's own
    folders, one indexed query.
    """
    from core.project_context import project_row_folder
    from core.workspace_context_sources import workspace_context_configured_files, workspace_context_path
    from registry.instruction_owners import INSTRUCTION_FOLDERS

    workspace = canonical(workspace)
    scopes = [workspace]
    for row in db.execute("SELECT name, path FROM projects").fetchall():
        root = project_row_folder(workspace, row)
        if root is not None:
            scopes.append(canonical(root))
    folders = tuple(dict.fromkeys(canonical(scope / folder) for scope in scopes for folder in INSTRUCTION_FOLDERS))
    files: dict[Path, None] = {}
    for name in workspace_context_configured_files(db=db, workspace=workspace):
        path = canonical(workspace_context_path(workspace, name))
        if contains(path, workspace):  # a name that resolves to the workspace or above it is no file
            continue
        if not any(contains(folder, path) for folder in folders):
            files[path] = None
    for external_id in _person_owned_external_ids(db):
        path = _external_path(external_id, workspace)
        if path is not None and _is_agent_instruction_file(path, workspace):
            files[canonical(path)] = None
    return folders, tuple(files)


@dataclass(frozen=True, slots=True)
class InstructionDenies:
    """The shell-only deny set a protected policy carries: shared folders and the person's agent files."""

    roots: tuple[Path, ...] = ()
    files: tuple[Path, ...] = ()

    def __post_init__(self) -> None:
        for name in ("roots", "files"):
            object.__setattr__(self, name, tuple(dict.fromkeys(canonical(path) for path in getattr(self, name))))

    @classmethod
    def for_shell(cls, workspace: Path) -> "InstructionDenies":
        """Read the live set: one project query and one indexed ownership query."""
        from infra.database import get_db

        db = get_db()
        try:
            return cls(*instruction_deny_paths(Path(workspace), db))
        finally:
            db.close()

    @property
    def paths(self) -> tuple[Path, ...]:
        return (*self.roots, *self.files)

    def rules(self, literal) -> list[str]:
        """Seatbelt rules: a subpath deny per folder, a literal deny per file, each also in any case.

        A literal rule misses a differently cased name that doesn't exist yet: on a
        case-insensitive volume a missing ``shared/standards`` made as ``shared/Standards``
        would still be read as the instruction folder. ``file-link`` covers a hard link
        made to a protected file from outside it.
        """
        ops = "file-write* file-link"
        return [*(f'(deny {ops} (subpath "{literal(path)}"))' for path in self.roots),
                *(f'(deny {ops} (regex #"^{sandbox_any_case(path)}(/.*)?$"))' for path in self.roots),
                *(f'(deny {ops} (literal "{literal(path)}"))' for path in self.files),
                *(f'(deny {ops} (regex #"^{sandbox_any_case(path)}$"))' for path in self.files)]

    def refusal(self, path: Path) -> str | None:
        """Word a refused shell write to one of these paths; file tools never call this."""
        from infra.product_events import emit_product_event

        candidate = canonical(path)
        if candidate in self.files:
            kind = "file"
        elif any(contains(root, candidate) for root in self.roots):
            kind = "folder"
        else:
            return None
        # No path in the event: how often allowed shell work meets this deny is the measure.
        emit_product_event("shell_instruction_deny", "refused", properties={"kind": kind})
        return f"{path} — {SHELL_INSTRUCTION_GUIDANCE}"
