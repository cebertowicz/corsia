"""Resolve the workspace location of a lifecycle-managed thread."""

import shutil
from pathlib import Path


def remove_worker_start_dirs(db, sid: str) -> None:
    """Remove the empty start paths of a worker already purged."""
    from automation.worker_inputs import remove_empty_start_dirs, worker_start_dirs

    remove_empty_start_dirs(worker_start_dirs(db, sid))


def remove_tree(path: Path) -> None:
    """Remove a purged tree or report the retained bytes without reopening it."""
    if not path.exists() and not path.is_symlink():
        return
    try:
        shutil.rmtree(path)
    except FileNotFoundError:
        pass  # Another remover reaching the same outcome is still success.
    if path.exists() or path.is_symlink():
        raise OSError(f"failed to remove lifecycle path: {path}")


def thread_dir(db, sid: str, project_id: str | None, workspace: Path) -> Path | None:
    """Resolve ``.threads/{id}`` through the public Workspace layout owner."""
    from core.workspace_layout import (
        resolve_project_root,
        resolve_thread_root,
        resolve_workspace_root,
    )

    scope = (
        resolve_project_root(workspace, project_id, db=db)
        if project_id
        else resolve_workspace_root(workspace)
    )
    return resolve_thread_root(scope, sid) if scope is not None else None
