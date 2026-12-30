"""The file that a workflow or lesson ending opens, for the rows of one page.

An ending names a workflow by the version that carries the correction, and a lesson by its id. Neither is a
path, so each is matched to one current file of the agent that wrote it, or to none: a version no task ran
under, one that two workflows share, and an id in no file or in two all open nothing.
"""

from __future__ import annotations

import json
import sqlite3
from collections import defaultdict
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from core.lesson_files import CAPTURE_DIR
from core.lesson_report_inventory import source_record
from core.skill_scanning import WantedSkills, skill_files

# What each ending names its file by.
_NAMED_BY = {"workflow": "workflow_version", "lesson": "lesson_id"}

Ended = tuple[str, str, str]


def ended_in(agent_id: str, ending: dict[str, Any]) -> Ended | None:
    """The agent, the kind of ending and what it names, when that can lead to a file."""
    outcome = str(ending.get("outcome"))
    named = ending.get(_NAMED_BY[outcome]) if outcome in _NAMED_BY else None
    return (agent_id, outcome, named) if named else None


def ending_files(db: sqlite3.Connection, ended: Iterable[Ended]) -> dict[Ended, str]:
    """The stored path of each ending's one file; an ending with none is left out."""
    asked: dict[str, dict[str, set[str]]] = {outcome: defaultdict(set) for outcome in _NAMED_BY}
    for agent, outcome, named in ended:
        asked[outcome][agent].add(named)
    return {**_workflow_files(db, asked["workflow"]), **_lesson_files(db, asked["lesson"])}


def _workflow_files(db: sqlite3.Connection, asked: dict[str, set[str]]) -> dict[Ended, str]:
    from tools.workflow_owners import thread_workflow_owners

    names = _workflow_names(db, set().union(*asked.values()))
    wanted = WantedSkills()
    found: dict[Ended, str] = {}
    for agent, versions in asked.items():
        known = {version: names[version] for version in versions if version in names}
        if not known:
            continue
        workflows = thread_workflow_owners(agent, db, wanted.naming(known.values()))
        found |= {(agent, "workflow", version): _stored(workflows[name].skill.path)
                  for version, name in known.items() if name in workflows}
    return found


def _workflow_names(db: sqlite3.Connection, versions: set[str]) -> dict[str, str]:
    """The one workflow whose tasks ran under each version. Two files saved together can share one."""
    return {row["workflow_version"]: row["name"] for row in db.execute(
        "SELECT workflow_version,MIN(workflow_ref) AS name FROM plan_nodes WHERE workflow_ref IS NOT NULL "
        "AND workflow_version IN (SELECT value FROM json_each(?)) "
        "GROUP BY workflow_version HAVING COUNT(DISTINCT workflow_ref)=1", (json.dumps(sorted(versions)),),
    )}


def _lesson_files(db: sqlite3.Connection, asked: dict[str, set[str]]) -> dict[Ended, str]:
    from core.skill_resolution import scope_roots
    from infra.config import WORKSPACE

    ids = set().union(*asked.values())
    wanted = WantedSkills()
    held: dict[Path, dict[str, set[Path]]] = {}
    found: dict[Ended, str] = {}
    for agent, lessons in asked.items():
        project = db.execute("SELECT project_id FROM threads WHERE id=?", (agent,)).fetchone()["project_id"]
        roots, _reason = scope_roots(thread_id=agent, project_id=project, workspace=WORKSPACE, db=db, wanted=wanted)
        for root in (root for root, scope, _id in roots if scope != "system"):
            if root not in held:
                held[root] = _lessons_in(root, ids)
        for lesson in lessons:
            files = set().union(*(held[root].get(lesson, set()) for root, scope, _id in roots if scope != "system"))
            if len(files) == 1:
                found[agent, "lesson", lesson] = _stored(files.pop())
    return found


def _lessons_in(root: Path, ids: set[str]) -> dict[str, set[Path]]:
    """The files under one root that hold each lesson now; a capture that became a trial no longer does."""
    found: dict[str, set[Path]] = defaultdict(set)
    for path in (*skill_files(root), *root.joinpath(*CAPTURE_DIR).glob("*.md")):
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeError):  # a file that can't be read can't be opened from the row either
            continue
        if not any(lesson in text for lesson in ids):  # parsing every skill would cost far more than reading it
            continue
        record = source_record(text, str(path))
        if record is not None and record["id"] in ids and record["state"] != "superseded":
            found[record["id"]].add(path)
    return found


def _stored(path: Path) -> str:
    """The path in the form an ending's instruction file is stored in."""
    from infra.config import WORKSPACE
    from tools.filesystem_gate import canonical_target_path

    return canonical_target_path(str(path), workspace=WORKSPACE)
