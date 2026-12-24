"""Where a project's folder sits in the workspace, picked by the project's name."""

from __future__ import annotations

from pathlib import Path

from infra import config


def _slugify(name: str) -> str:
    """Convert a project name to its workspace directory slug."""
    slug = name.lower().replace(" ", "-")
    if (
        not slug
        or slug in {".", ".."}
        or Path(slug).name != slug
        or "/" in slug
        or "\\" in slug
        or "\x00" in slug
    ):
        raise ValueError(
            "Project name must produce a single directory name inside projects/"
        )
    return slug


def project_folder(name: str) -> Path:
    """The folder a new project of this name gets. Raises ``ValueError`` for a name that picks none."""
    return config.WORKSPACE / "projects" / _slugify(name)
