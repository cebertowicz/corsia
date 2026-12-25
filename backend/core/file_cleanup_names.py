"""Which of a night's paths its notes count instead of naming.

The CORSIA agent's report gives no path under a project set to Local models only. The
project's setting alone decides, never the model the agent is on. When the settings or
the folders cannot be read, every path is counted. What is due to leave isn't sorted
here: ``core.file_cleanup_warned`` finds an agent that may open it.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
from typing import TYPE_CHECKING, NamedTuple

from loguru import logger

from core.file_cleanup_state import failure_category
from infra import config

if TYPE_CHECKING:
    from tools.project_fence import FencedRoot


class Rules(NamedTuple):
    """The settings that decide which paths a note may name."""

    local_only: set[str]
    corsia_agent: str | None


@dataclass(frozen=True)
class CountedOnly:
    """The paths the report only counts, each with its project's name; None when nobody could tell."""

    stuck: dict[str, str | None] = field(default_factory=dict)
    undeclared: dict[str, str | None] = field(default_factory=dict)


def counted_only(db, result: dict) -> CountedOnly:
    """Sort out one night's paths.

    This reads folders, so call it outside any write transaction, and in the one that
    writes the notes ask ``still_sorted``.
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


def sorting_rules(db) -> Rules | None:
    """What a night's paths are sorted by, to read before any is; None when it cannot be read."""
    from infra.corsia_agent import get_corsia_agent
    from llm.locality import cloud_off_project_ids

    try:
        return Rules(cloud_off_project_ids(db=db), get_corsia_agent(db=db))
    except Exception as error:
        logger.warning("file cleanup note settings: {}", failure_category(error))
        return None


def still_sorted(db, rules: Rules | None, projects: Mapping[str, str | None]) -> bool:
    """Whether those settings, and the project of each agent that is told, are the same when the notes are written.

    Settings that could not be read before are not read again here: every path of the report is then only counted.
    """
    now = dict(db.execute("SELECT id,project_id FROM threads WHERE id IN (SELECT value FROM json_each(?))",
                          (json.dumps(list(projects)),)).fetchall())
    return now == projects and (rules is None or sorting_rules(db) == rules)


def _projects(fence, names: Iterable[str], path_of: Callable[[str], Path]) -> dict[str, str | None]:
    """The names the fence holds, with their projects. A night can list tens of thousands from a few folders.

    What a folder's place says goes for all in it, but for a link, which leads elsewhere, and a
    project's own folder.
    """
    from tools.host_path_resolution import containment_key

    homes = {containment_key(Path(form.name)) for root in fence.roots for form in root.forms}
    folders: dict[Path, FencedRoot | None] = {}
    held = {}
    for name in names:
        path = path_of(name)
        if containment_key(Path(path.name)) in homes or os.path.islink(path):
            root = fence.matching_root(path)
        else:
            if path.parent not in folders:
                folders[path.parent] = fence.matching_root(path.parent)
            root = folders[path.parent]
        if root:
            held[name] = root.project
    return held
