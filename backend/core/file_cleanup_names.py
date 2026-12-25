"""Which of a night's paths its notes count instead of naming.

A path under a project set to Local models only is named only to an agent of that
project. The project's setting alone decides, never the model a reader is on. When
the settings or the folders cannot be read, every path is counted.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path

from loguru import logger

from core.file_cleanup_state import failure_category
from infra import config


@dataclass(frozen=True)
class CountedOnly:
    """The paths the notes only count, each with its project's name; None when nobody could tell."""

    stuck: dict[str, str | None] = field(default_factory=dict)
    undeclared: dict[str, str | None] = field(default_factory=dict)
    leaving: dict[str, dict[str, str | None]] = field(default_factory=dict)  # by the agent warned


def counted_only(db, result: dict) -> CountedOnly:
    """Sort out one night's paths. This reads folders, so call it outside any write transaction."""
    stuck, undeclared = result.get("stuck", ()), result.get("undeclared") or ()
    leaving = result.get("leaving", {})
    workspace = Path(config.WORKSPACE)
    try:
        from tools.project_fence import fence_for_project

        inside = fence_for_project(workspace, db, None)
        return CountedOnly(
            _projects(inside, stuck, Path),
            _projects(inside, undeclared, workspace.joinpath),
            {owner: _outside_reader(db, workspace, owner, found) for owner, items in leaving.items()
             if (found := _projects(inside, items, Path))},
        )
    except Exception as error:
        logger.warning("file cleanup note names: {}", failure_category(error))
        return CountedOnly(dict.fromkeys(stuck), dict.fromkeys(undeclared),
                           {owner: dict.fromkeys(items) for owner, items in leaving.items()})


def _outside_reader(db, workspace: Path, owner: str, paths: Iterable[str]) -> dict[str, str | None]:
    """The paths left when the agent warned is no longer in the project that holds them."""
    from infra.corsia_agent import get_corsia_agent
    from tools.project_fence import fence_for_project

    row = db.execute("SELECT project_id FROM threads WHERE id=?", (owner,)).fetchone()
    project = row[0] if row and owner != get_corsia_agent(db=db) else None
    return _projects(fence_for_project(workspace, db, project), paths, Path)


def _projects(fence, names: Iterable[str], path_of: Callable[[str], Path]) -> dict[str, str | None]:
    return {name: root.project for name in names if (root := fence.matching_root(path_of(name)))}
