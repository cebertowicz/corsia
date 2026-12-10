"""Instruction files the protected shell cannot write.

Every-turn instructions live in a scope's ``context/`` and ``shared/standards/``
folders. Their owner is the person or the scope's lead, and file tools already refuse
anyone else. The shell is enforced by the renderers, so this inventory feeds both: the
Seatbelt profile and the Linux bind list. Folder denies cover the shared workspace
and project folders. An agent's own folders stay writable, except the single files
the person owns inside them.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from infra.workspace_paths import WorkspaceReference
from tools.host_path_resolution import canonical, contains
from tools.sandbox_git import sandbox_any_case

# Folders (relative to a scope root) whose files are the person's or the lead's.
INSTRUCTION_FOLDERS = (Path("context"), Path("shared/standards"))
_THREADS = ".threads"
_PERSON = "ui"
SHELL_INSTRUCTION_GUIDANCE = (
    "This file is the person's or the scope lead's instruction file, so a shell command "
    "cannot change it. Change it with the file tools if you may edit it; if not, suggest the change "
    "on the file."
)


def _person_owned_external_ids(db) -> list[str]:
    from registry.identity_bridge import OWNER_REGISTRATION_STATES

    marks = ",".join("?" for _ in OWNER_REGISTRATION_STATES)
    # CROSS JOIN starts at the person's registrations, which idx_artifact_registrations_thread serves.
    rows = db.execute(
        "SELECT i.external_id FROM artifact_registrations r "
        "CROSS JOIN artifact_identities i ON r.artifact_id = i.id "
        f"WHERE r.parent_thread_id = ? AND r.relationship_state IN ({marks}) "
        "AND i.integration = 'workspace' AND i.state = 'active' "
        "AND (i.external_id LIKE '%/.threads/%/context/%' "
        "OR i.external_id LIKE '%/.threads/%/shared/standards/%')",
        (_PERSON, *OWNER_REGISTRATION_STATES),
    ).fetchall()
    return [str(row["external_id"]) for row in rows]


def _external_path(external_id: str, workspace: Path) -> Path | None:
    """Map a stored file identity, logical or absolute, to its path."""
    try:
        if external_id.startswith("workspace://"):
            return workspace.joinpath(*WorkspaceReference.parse(external_id).parts)
    except ValueError:
        return None
    path = Path(external_id)
    return path if path.is_absolute() else None


def _in_agent_instruction_folder(path: Path, workspace: Path) -> bool:
    """Whether ``path`` is a file under ``<scope>/.threads/<id>/context`` or ``.../shared/standards``."""
    try:
        parts = path.relative_to(workspace).parts
    except ValueError:
        return False
    for index, part in enumerate(parts):
        if part != _THREADS:
            continue
        rest = parts[index + 2:]
        return (len(rest) >= 2 and rest[0] == "context") or (len(rest) >= 3 and rest[:2] == ("shared", "standards"))
    return False


def instruction_deny_paths(workspace: Path, db) -> tuple[tuple[Path, ...], tuple[Path, ...]]:
    """Return (folders, files) the shell cannot write: shared folders, person-owned agent files.

    Folders come from the workspace root and each project folder, read as the project fence
    reads them (``project_row_folder``): a project whose folder does not resolve adds none,
    and never stops the shell. Files are the person's registrations under an agent's own
    folders, one indexed query.
    """
    from core.project_context import project_row_folder

    workspace = canonical(workspace)
    scopes = [workspace]
    for row in db.execute("SELECT name, path FROM projects").fetchall():
        root = project_row_folder(workspace, row)
        if root is not None:
            scopes.append(canonical(root))
    folders = tuple(dict.fromkeys(canonical(scope / folder) for scope in scopes for folder in INSTRUCTION_FOLDERS))
    files: dict[Path, None] = {}
    for external_id in _person_owned_external_ids(db):
        path = _external_path(external_id, workspace)
        if path is not None and _in_agent_instruction_folder(path, workspace):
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
        candidate = canonical(path)
        if candidate in self.files or any(contains(root, candidate) for root in self.roots):
            return f"{path} — {SHELL_INSTRUCTION_GUIDANCE}"
        return None
