"""The configured context sources, read once for a sweep that classifies many paths."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from core.context_source_paths import _entry_path


@dataclass(frozen=True, slots=True)
class WorkspaceFacts:
    """The workspace bootloader's shared facts, read once per sweep instead of once per path:
    the settings row's configured list, the ``context/`` scan it merges, and every configured
    path resolved the way the loaders resolve it. A path classified against these gets the
    answer the per-path reads would give."""

    names: tuple[str, ...]
    configured: tuple[Path, ...]
    source_paths: tuple[Path, ...]


def workspace_facts(workspace: Path, db) -> WorkspaceFacts:
    """Read the workspace bootloader facts once; one sweep shares them across every path."""
    from core.workspace_context_sources import workspace_context_bootloader_files, workspace_context_path

    names = tuple(workspace_context_bootloader_files(db=db, workspace=workspace))
    return WorkspaceFacts(
        names=names,
        configured=tuple(workspace_context_path(workspace, name) for name in names),
        source_paths=tuple(configured_source_paths(workspace, db, files=list(names))),
    )


def configured_source_paths(workspace: Path, db, *, files: list[str] | None = None) -> set[Path]:
    """Every path a configured list loads: the workspace list and live threads' lists. ``files``
    passes an already-read workspace bootloader list, so a sweep reads the settings row once."""
    from core.bootloader_management import _json_list
    from core.workspace_context_sources import (
        workspace_context_bootloader_files,
        workspace_context_path,
    )

    if files is None:
        files = workspace_context_bootloader_files(db=db, workspace=workspace)
    paths = {
        workspace_context_path(workspace, name)
        for name in files
    }
    rows = db.execute(
        "SELECT bootloader_files FROM threads "
        "WHERE bootloader_files IS NOT NULL AND archived_at IS NULL"
    ).fetchall()
    for row in rows:
        for entry in _json_list(row["bootloader_files"]) or []:
            paths.add(_entry_path(entry, workspace))
    return paths
