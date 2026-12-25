"""Which of a night's paths its notes count instead of naming.

A path under a project set to Local models only is named only to an agent of that
project. The project's setting alone decides, never the model a reader is on. When
the settings or the folders cannot be read, every path is counted.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
from typing import TYPE_CHECKING, NamedTuple

from loguru import logger

from core.file_cleanup_state import failure_category
from infra import config
from prompts.file_cleanup_text import Leaving

if TYPE_CHECKING:
    from tools.project_fence import FencedRoot


class _Rules(NamedTuple):
    local_only: set[str]
    corsia_agent: str | None
    readers: dict[str, str | None]  # each agent told, with its project


@dataclass(frozen=True)
class CountedOnly:
    """The paths the notes only count, each with its project's name; None when nobody could tell."""

    stuck: dict[str, str | None] = field(default_factory=dict)
    undeclared: dict[str, str | None] = field(default_factory=dict)
    leaving: dict[str, dict[str, str | None]] = field(default_factory=dict)  # by the agent told
    rules: _Rules | None = None  # what this was sorted by; None when every path is counted


def counted_only(db, result: dict, warned: Mapping[str, Sequence[Leaving]] | None = None) -> CountedOnly:
    """Sort out one night's paths; ``warned`` is what each agent is told is leaving, whoever's it is.

    This reads folders, so call it outside any write transaction, and in the one that
    writes the notes ask ``still_sorted``.
    """
    stuck, undeclared = result.get("stuck", ()), result.get("undeclared") or ()
    leaving = {reader: [item.path for item in items] for reader, items in (warned or {}).items()}
    workspace = Path(config.WORKSPACE)
    try:
        from tools.project_fence import fence_for_project

        rules = _rules(db, leaving)  # Read first, so a change while this sorts shows.
        inside = fence_for_project(workspace, db, None)
        return CountedOnly(
            _projects(inside, stuck, Path),
            _projects(inside, undeclared, workspace.joinpath),
            {reader: _outside_reader(db, workspace, reader, found) for reader, paths in leaving.items()
             if (found := _projects(inside, paths, Path))},
            rules,
        )
    except Exception as error:
        logger.warning("file cleanup note names: {}", failure_category(error))
        return CountedOnly(dict.fromkeys(stuck), dict.fromkeys(undeclared),
                           {reader: dict.fromkeys(paths) for reader, paths in leaving.items()})


def still_sorted(db, unnamed: CountedOnly) -> bool:
    """Whether the settings and projects these paths were sorted by are still the same."""
    return unnamed.rules is None or unnamed.rules == _rules(db, unnamed.rules.readers)


def _rules(db, readers: Iterable[str]) -> _Rules:
    from infra.corsia_agent import get_corsia_agent
    from llm.locality import cloud_off_project_ids

    told = dict(db.execute("SELECT id,project_id FROM threads WHERE id IN (SELECT value FROM json_each(?))",
                           (json.dumps(list(readers)),)).fetchall())
    return _Rules(cloud_off_project_ids(db=db), get_corsia_agent(db=db), {reader: told.get(reader) for reader in readers})


def _outside_reader(db, workspace: Path, reader: str, paths: Iterable[str]) -> dict[str, str | None]:
    """The paths left when the agent told is not in the project that holds them."""
    from infra.corsia_agent import get_corsia_agent
    from tools.project_fence import fence_for_project

    row = db.execute("SELECT project_id FROM threads WHERE id=?", (reader,)).fetchone()
    project = row[0] if row and reader != get_corsia_agent(db=db) else None
    return _projects(fence_for_project(workspace, db, project), paths, Path)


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
