"""Which saved files are guidance history (issue #2272, design §8 "0a Commit on save").

Guidance is ``skills/<name>/SKILL.md``, its ``corsia.yaml`` sidecar and ``skills/<name>/evals/**`` in the
workspace, a project or a thread tray, plus every path the context-source
loaders load (:func:`context_source_paths.classify_context_source` is that
authority). System package content never matches, and neither does a path
whose real file is a symlink, leaves the workspace or is not a regular file.
"""

from __future__ import annotations

import glob
import os
from pathlib import Path

from loguru import logger

from core.context_source_paths import (
    _PROJECTS_DIR,
    _THREADS_DIR,
    _absolute,
    classify_context_source,
)
from core.workspace_facts import WorkspaceFacts, configured_source_paths
from infra.fs_durability import is_beside

_TIERS = {"workspace_context": "workspace", "project_context": "project", "thread_context": "agent"}
# Pathspecs that only bound the sweep's status walk; each candidate is still classified.
_SHAPES = ("skills/*/SKILL.md", "skills/*/corsia.yaml", "skills/*/evals/**", "context/*.md", "context/roles/*/*.md")


def _skill_tier(parts: tuple[str, ...]) -> str | None:
    tier = "workspace"
    if len(parts) >= 2 and parts[0] == _PROJECTS_DIR:
        parts, tier = parts[2:], "project"
    if len(parts) >= 2 and parts[0] == _THREADS_DIR:
        parts, tier = parts[2:], "agent"
    if len(parts) < 3 or parts[0] != "skills" or parts[1] in ("", ".", ".."):
        return None
    if is_beside(parts[-1]):  # a copy a crash or a failed save left in evals is no one's edit
        return None
    return tier if parts[2] in (("SKILL.md", "corsia.yaml") if len(parts) == 3 else ("evals",)) else None


def _real_file(absolute: Path, root: Path) -> bool:
    """No symlink below the workspace root: the real path is the lexical one, a regular file or absent."""
    real, real_root = Path(os.path.realpath(absolute)), Path(os.path.realpath(root))
    base = next((base for base in (root, real_root) if absolute.is_relative_to(base)), None)
    if base is None:
        return False
    if real.is_relative_to(real_root) and real.relative_to(real_root) == absolute.relative_to(base):
        if real.is_file() or not os.path.lexists(real):
            return True
    logger.warning("guidance path {} skipped: a symlink, leaving the workspace or not a regular file", absolute)
    return False


def classify_guidance_path(
    path: str | Path, *, workspace: str | Path, db, facts: WorkspaceFacts | None = None,
) -> str | None:
    """The ``Scope`` trailer (e.g. ``skill, agent scope``) of a guidance path, or ``None``.
    ``facts`` passes one sweep's already-read workspace facts; the answer is the same."""
    absolute, root = _absolute(path), _absolute(workspace)
    if absolute is None or root is None:
        return None
    if not _real_file(absolute, root):
        return None
    if absolute.is_relative_to(root) and (tier := _skill_tier(absolute.relative_to(root).parts)):
        return f"skill, {tier} scope"
    for change in classify_context_source(absolute, workspace=root, db=db, facts=facts):
        if change.object_kind in _TIERS:
            return f"context, {_TIERS[change.object_kind]} scope"
    return None


def _guidance_shapes() -> tuple[str, ...]:
    """The lexical workspace shapes which may contain guidance, excluding unrelated trees."""
    return tuple(
        f"{prefix}{shape}"
        for scope in ("", f"{_PROJECTS_DIR}/*/")
        for prefix in (scope, f"{scope}{_THREADS_DIR}/*/")
        for shape in _SHAPES
    )


def _subdirs(base: Path) -> list[Path]:
    """The directories under ``base``, or none when it cannot be listed."""
    try:
        return sorted(path for path in base.iterdir() if path.is_dir())
    except OSError:
        return []


def _new_file_specs(root: Path) -> list[str]:
    """The guidance shapes under each ``skills`` and ``context`` folder that exists, in the root,
    ``.threads/<id>``, each project and each project's threads. Naming the folder keeps the untracked
    walk to folders that are there; naming the shape keeps a skill's other files out of the answer."""
    scopes = [root]
    threads = root / _THREADS_DIR
    projects = root / _PROJECTS_DIR
    if threads.is_dir():
        scopes += _subdirs(threads)
    if projects.is_dir():
        for project in _subdirs(projects):
            scopes.append(project)
            inner = project / _THREADS_DIR
            if inner.is_dir():
                scopes += _subdirs(inner)
    specs = []
    for scope in scopes:
        # Git reads a backslash in a pattern as an escape; ``glob.escape`` leaves it alone.
        name = scope.relative_to(root).as_posix().replace("\\", "\\\\")
        prefix = "" if scope == root else f"{glob.escape(name)}/"
        specs += [f":(glob){prefix}{shape}" for shape in _SHAPES if (scope / shape.split("/")[0]).is_dir()]
    return specs


def sweep_pathspecs(workspace: Path, db, facts: WorkspaceFacts | None = None) -> tuple[list[str], list[str]]:
    """The sweep's two Git pathspec lists, workspace-relative.

    The first bounds the search for *changed and deleted* files: today's glob shapes plus every
    configured source path; the caller runs it with ``--untracked-files=no``. The second bounds
    the search for *new* files: every configured source path plus the same shapes, only under the
    ``skills`` and ``context`` folders that exist. ``facts`` passes one sweep's already-read
    configured paths."""
    root = workspace.resolve(strict=False)
    paths = facts.source_paths if facts is not None else configured_source_paths(workspace, db)
    configured_specs = [
        f":(literal){path.resolve(strict=False).relative_to(root).as_posix()}"
        for path in sorted(paths) if path.resolve(strict=False).is_relative_to(root)
    ]
    shapes = [f":(glob){shape}" for shape in _guidance_shapes()]
    return [*shapes, *configured_specs], [*configured_specs, *_new_file_specs(root)]
