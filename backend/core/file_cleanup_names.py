"""Which of a night's paths its notes count instead of naming.

The CORSIA agent's report gives no path under a project set to Local models only. The
project's setting alone decides, never the model the agent is on. When the settings or
the folders cannot be read, every path is counted. What is due to leave isn't sorted
here: ``core.file_cleanup_warned`` finds an agent that may open it.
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
    """The paths the report only counts, each with its project's name; None when nobody could tell."""

    stuck: dict[str, str | None] = field(default_factory=dict)
    undeclared: dict[str, str | None] = field(default_factory=dict)


def counted_only(db, result: dict) -> CountedOnly:
    """Sort out one night's paths.

    This reads folders, so call it outside any write transaction.
    """
    stuck, undeclared = result.get("stuck", ()), result.get("undeclared") or ()
    workspace = Path(config.WORKSPACE)
    try:
        from tools.project_fence import fence_for_project

        inside = fence_for_project(workspace, db, None)
        return CountedOnly(
            _projects(inside, stuck, Path),
            _projects(inside, undeclared, workspace.joinpath),
        )
    except Exception as error:
        logger.warning("file cleanup note names: {}", failure_category(error))
        return CountedOnly(dict.fromkeys(stuck), dict.fromkeys(undeclared))


def _projects(fence, names: Iterable[str], path_of: Callable[[str], Path]) -> dict[str, str | None]:
    return {name: root.project for name in names if (root := fence.matching_root(path_of(name)))}
