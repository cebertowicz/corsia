"""One answer to "which registered file does this path name, inside this scope?".

Chat reference cards use this lookup. Document reads and the revision route share
``path_allowed`` for scope checks, including shared context files, workspace skills
and role files, with their own identity and read semantics.
"""

from __future__ import annotations

from pathlib import Path
from stat import S_ISREG
from typing import Any, NamedTuple

from core.context_source_paths import role_file_label
from core.role_context_sources import ROLE_ORDER
from core.skill_scanning import skill_files
from core.system_projection import is_system_projection_path
from core.workspace_context_sources import is_workspace_context_file
from core.workspace_layout import resolve_workspace_root
from infra import config
from registry import service as registry_service


class FileLookup(NamedTuple):
    """What one path names. ``artifact`` is set only for an allowed, existing file."""

    path: Path | None
    allowed: bool
    is_file: bool
    artifact: dict[str, Any] | None
    has_identity: bool = False


def shared_context_path(path: Path, *, db=None) -> bool:
    """Whether every scope reads ``path``: a workspace context file, a System projection file, or a workspace skill or role file.

    Only the files the loaders deliver to every scope qualify: a role file
    they read, and a ``SKILL.md`` in the workspace or a role's skill folder.
    Anything else under those folders stays with the workspace scope, as does
    saving any of them.
    """
    if is_system_projection_path(path, config.WORKSPACE) or is_workspace_context_file(path, config.WORKSPACE, db=db):
        return True
    root = resolve_workspace_root(config.WORKSPACE).resolve(strict=False)
    resolved = path.resolve(strict=False)
    if role_file_label(resolved, root) is not None:
        return True
    if resolved.name != "SKILL.md":
        return False
    skill_roots = (root, *(root / "context" / "roles" / role for role in ROLE_ORDER))
    return any(resolved in skill_files(skill_root) for skill_root in skill_roots)


def path_allowed(path: Path, bases: list[Path], *, db=None) -> bool:
    """Whether ``path`` is under a scope root or is a context file every scope reads."""
    return any(path == b or b in path.parents for b in bases) or shared_context_path(path, db=db)


class ReadRefused(Exception):
    """Why ``checked_read`` refused a path: ``missing``, ``outside`` the scope, or ``not_file``."""

    def __init__(self, reason: str, detail: str = "") -> None:
        super().__init__(detail or reason)
        self.reason = reason


def checked_read(raw_path: str, bases: list[Path], *, db=None) -> Path:
    """The one read-scope gate: ``raw_path`` as it resolves now, an existing file inside ``bases``.

    Every read of a file's bytes passes through here (a document open, raw image
    serving, the image a region comment is on), so the answers cannot differ.
    """
    try:
        path = Path(raw_path).expanduser().resolve(strict=True)
    except OSError as exc:
        raise ReadRefused("missing", str(exc)) from exc
    if not path_allowed(path, bases, db=db):
        raise ReadRefused("outside")
    if not path.is_file():
        raise ReadRefused("not_file")
    return path


def lookup_file(raw_path: str, bases: list[Path], *, db=None, strict: bool = False) -> FileLookup:
    """Resolve a path to its file and registered identity within the scope."""
    try:
        candidate = Path(raw_path).expanduser().resolve()
    except OSError:
        if strict:
            raise
        return FileLookup(None, False, False, None)
    if not path_allowed(candidate, bases, db=db):
        return FileLookup(candidate, False, False, None)
    if not _is_file(candidate, strict):
        return FileLookup(candidate, True, False, None)
    identity = registry_service.prepare_file_identity(str(candidate), db=db)
    if identity is None:
        return FileLookup(candidate, True, True, None)
    artifact, has_identity = registry_service.inspect_file_identity(identity, db=db)
    return FileLookup(candidate, True, True, artifact, has_identity)


def _is_file(candidate: Path, strict: bool) -> bool:
    if not strict:
        return candidate.is_file()
    try:
        return S_ISREG(candidate.stat().st_mode)
    except (FileNotFoundError, NotADirectoryError):
        return False
