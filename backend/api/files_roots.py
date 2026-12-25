"""Root discovery and tree helpers for the files API."""

from __future__ import annotations

from datetime import datetime, timezone
import os
from pathlib import Path
from typing import Any, Callable

from fastapi import HTTPException

from doceditor.document_scope import (
    ProjectNotFound,
    card_roots as _card_roots,
    resolve_project as _resolve_project,
    scope_bases as _scope_bases,
    scope_roots as _scope_roots,
)
from infra import config
from infra.workspace_paths import looks_like_workspace_reference
from registry import service as registry_service
from registry.doc_freshness import freshness
from registry.identity_metadata import parse_metadata
from registry.shared_principals import is_under_shared_roots, person_owner_label, shared_roots

MAX_NODES = 2000
_PRUNE_DIRS = {
    "node_modules", "__pycache__", "dist", "build", ".venv", "venv",
    ".worktrees", ".git",
}


def resolve_project(project_id: str, db) -> tuple[Path | None, list[tuple[str, Path]]]:
    try:
        return _resolve_project(project_id, db)
    except ProjectNotFound as exc:
        raise HTTPException(404, str(exc)) from exc


def scope_bases(project_id: str | None, db) -> list[Path]:
    try:
        return _scope_bases(project_id, db)
    except ProjectNotFound as exc:
        raise HTTPException(404, str(exc)) from exc


def scope_roots(project_id: str | None, db) -> tuple[Path | None, list[Path]]:
    try:
        return _scope_roots(project_id, db)
    except ProjectNotFound as exc:
        raise HTTPException(404, str(exc)) from exc


def card_roots(project_id: str | None, db) -> tuple[Path | None, list[Path], Path | None]:
    try:
        return _card_roots(project_id, db)
    except ProjectNotFound as exc:
        raise HTTPException(404, str(exc)) from exc


def tree_roots(project_id: str | None, db) -> list[dict]:
    """The scope's doc roots as listing entries: id, label, kind, path, in order.

    The one place that builds them. Nothing here touches the filesystem beyond
    the symlink resolution ``resolve_project`` already does, so a caller that
    only needs the root paths (a chat link resolving where a file lives) stops
    here; ``GET /tree`` walks and annotates what this returns.
    """
    roots: list[dict] = []
    if project_id:
        planning, repos = resolve_project(project_id, db)
        if planning:
            roots.append({"id": "planning", "label": "Project", "kind": "workspace", "path": str(planning)})
        for name, p in repos:
            roots.append({"id": f"repo:{name}", "label": name, "kind": "repo", "path": str(p)})
    else:
        roots.append({"id": "ws", "label": "Workspace", "kind": "workspace", "path": str(config.WORKSPACE.resolve())})
    return roots


def walk(root: Path, closed: Callable[[Path], object] = lambda folder: None) -> tuple[list[dict], bool]:
    """The files under ``root``, without the folders ``closed`` answers for."""
    nodes: list[dict] = []
    capped = False
    for dirpath, dirnames, filenames in os.walk(root):
        directory = Path(dirpath)
        dirnames[:] = sorted(
            name for name in dirnames
            if not name.startswith(".") and name.lower() not in _PRUNE_DIRS and not closed(directory / name)
        )
        if directory == root and root == config.WORKSPACE.resolve() and "projects" in dirnames:
            dirnames.remove("projects")
        for name in sorted(filenames):
            if name.startswith("."):
                continue
            path = directory / name
            rel = path.relative_to(root)
            try:
                stat = path.stat()
            except OSError:
                continue
            nodes.append({
                "rel": str(rel),
                "name": name,
                "size": stat.st_size,
                "mtime": stat.st_mtime,
                "tmp": registry_service.is_tmp(rel),
            })
            if len(nodes) >= MAX_NODES:
                capped = True
                return nodes, capped
    return nodes, capped


def artifact_index(db) -> dict:
    rows = db.execute(
        """SELECT i.id, i.external_id, i.path, i.description, i.metadata,
                  r.parent_thread_id, i.updated_at,
                  s.title AS owner_title
           FROM artifact_identities i
           JOIN artifact_registrations r ON r.artifact_id=i.id
           LEFT JOIN threads s ON s.id=r.parent_thread_id
           WHERE i.integration='workspace' AND i.state='active'
             AND r.relationship_state IN ('owner-pinned', 'owner-active')"""
    ).fetchall()
    by_path: dict[str, Any] = {}
    ranks: dict[str, tuple[bool, str, str]] = {}
    for raw in rows:
        row = dict(raw)
        path = row["path"] or row["external_id"]
        rank = (
            looks_like_workspace_reference(row["external_id"]),
            row["updated_at"],
            row["id"],
        )
        if path not in ranks or rank > ranks[path]:
            by_path[path] = row
            ranks[path] = rank
    return by_path


def shared_projector(db, *, user_id: str | None = None) -> Callable[[str, dict], None]:
    """Add owner name and freshness to a shared-document row, on demand.

    Resolving every indexed path costs ~8 syscalls each, so the tree pays
    it only for rows its walk matched. Roots and owner names resolve once.
    """
    roots = shared_roots(workspace=config.WORKSPACE, db=db)
    labels: dict[tuple[str, str | None], str] = {}
    seen: set[str] = set()
    now = datetime.now(timezone.utc)

    def project(path: str, row: dict) -> None:
        if path in seen:
            return
        seen.add(path)
        if not is_under_shared_roots(path, roots):
            return
        owner = row["parent_thread_id"]
        metadata = parse_metadata(row["metadata"])
        key = (owner, metadata.get("owner_user_id"))
        if key not in labels:
            labels[key] = person_owner_label(owner, db=db, user_id=user_id, owner_user_id=key[1])
        row["owner_name"] = labels[key]
        row["freshness"] = freshness(path, metadata, now)

    return project


def annotate(
    nodes: list[dict],
    root: Path,
    by_path: dict,
    project: Callable[[str, dict], None],
) -> None:
    for node in nodes:
        path = str(root / node["rel"])
        row = by_path.get(path)
        if row:
            project(path, row)
            node["artifact"] = {
                "id": row["id"],
                "description": row["description"],
                "owner_thread_id": row["parent_thread_id"],
                "owner_thread": row["owner_title"],
                "updated_at": row["updated_at"],
            }
            if "freshness" in row:
                node["owner_name"] = row["owner_name"]
                node["freshness"] = {"state": row["freshness"]["state"]}
