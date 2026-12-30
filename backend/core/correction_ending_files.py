"""The file that a workflow or lesson ending opens, for the rows of one page.

An ending names a workflow by the version that carries the correction, and a lesson by its id. Neither is a
path, so each is matched to one current file of the agent that wrote it, or to none: a version no task ran
under, one that two workflows share, a workflow name or an id in no file or in two, and a file outside the
workspace all open nothing. Finding a file writes none: the System files are looked at as they are.
"""

from __future__ import annotations

import json
import sqlite3
from collections import defaultdict
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from core.context_links import LEFT_OUT
from core.lesson_files import CAPTURE_DIR
from core.lesson_report_inventory import source_record
from core.skill_scanning import WantedSkills, skill_files
from core.system_projection import projected_skill_file
from infra.guidance_history_paths import SYSTEM_VERSION_PREFIX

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
    from infra.config import WORKSPACE

    asked: dict[str, dict[str, set[str]]] = {outcome: defaultdict(set) for outcome in _NAMED_BY}
    for agent, outcome, named in ended:
        asked[outcome][agent].add(named)
    # Answered here as not available, so no scan asks for the System root: asking can rewrite its files.
    wanted = WantedSkills(system={WORKSPACE: None})
    return {**_workflow_files(db, asked["workflow"], wanted), **_lesson_files(db, asked["lesson"], wanted)}


def _workflow_files(db: sqlite3.Connection, asked: dict[str, set[str]], wanted: WantedSkills) -> dict[Ended, str]:
    from infra.config import WORKSPACE

    names = _workflow_names(db, set().union(*asked.values()))
    found: dict[Ended, str] = {}
    for agent, versions in asked.items():
        known = {version: names[version] for version in versions if version in names}
        system = {version for version in known if version.startswith(SYSTEM_VERSION_PREFIX)}
        own = _skills_named(db, agent, wanted.naming(known[version] for version in known.keys() - system))
        for version, name in known.items():
            files = {projected_skill_file(WORKSPACE, name)} if version in system else own.get(name, set())
            if len(files) == 1 and (file := files.pop()) is not None and _inside(file):
                found[agent, "workflow", version] = _stored(file)
    return found


def _skills_named(db: sqlite3.Connection, agent: str, wanted: WantedSkills) -> dict[str, set[Path]]:
    """Every file the agent may read that declares each name, the ones another file overrides too.

    A version doesn't say which of two files with one name it belongs to.
    """
    from core.skill_resolution import resolve_effective_skills
    from infra.config import WORKSPACE

    found: dict[str, set[Path]] = defaultdict(set)
    if wanted.names:
        skills = resolve_effective_skills(
            thread_id=agent, project_id=_project(db, agent), workspace=WORKSPACE, db=db, wanted=wanted)
        for skill in (*skills.included, *skills.omitted):
            if LEFT_OUT not in skill.errors:
                found[skill.name].add(skill.path)
    return found


def _project(db: sqlite3.Connection, agent: str) -> str | None:
    return db.execute("SELECT project_id FROM threads WHERE id=?", (agent,)).fetchone()["project_id"]


def _workflow_names(db: sqlite3.Connection, versions: set[str]) -> dict[str, str]:
    """The one workflow whose tasks ran under each version. Two files saved together can share one."""
    return {row["workflow_version"]: row["name"] for row in db.execute(
        "SELECT workflow_version,MIN(workflow_ref) AS name FROM plan_nodes WHERE workflow_ref IS NOT NULL "
        "AND workflow_version IN (SELECT value FROM json_each(?)) "
        "GROUP BY workflow_version HAVING COUNT(DISTINCT workflow_ref)=1", (json.dumps(sorted(versions)),),
    )}


def _lesson_files(db: sqlite3.Connection, asked: dict[str, set[str]], wanted: WantedSkills) -> dict[Ended, str]:
    from core.skill_resolution import scope_roots
    from infra.config import WORKSPACE

    ids = set().union(*asked.values())
    held: dict[Path, dict[str, set[Path]]] = {}
    found: dict[Ended, str] = {}
    for agent, lessons in asked.items():
        roots, _reason = scope_roots(
            thread_id=agent, project_id=_project(db, agent), workspace=WORKSPACE, db=db, wanted=wanted)
        for root, _scope, _id in roots:
            if root not in held:
                held[root] = _lessons_in(root, ids)
        for lesson in lessons:
            files = set().union(*(held[root].get(lesson, set()) for root, _scope, _id in roots))
            if len(files) == 1:
                found[agent, "lesson", lesson] = _stored(files.pop())
    return found


def _lessons_in(root: Path, ids: set[str]) -> dict[str, set[Path]]:
    """The files under one root that hold each lesson now; a capture that became a trial no longer does."""
    found: dict[str, set[Path]] = defaultdict(set)
    for path in (*skill_files(root), *root.joinpath(*CAPTURE_DIR).glob("*.md")):
        if not _inside(path):
            continue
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


def _inside(path: Path) -> bool:
    """Whether the file really is in the workspace; asked before one is read, as the lesson report does."""
    from core.workspace_layout import resolve_workspace_root
    from infra.config import WORKSPACE

    try:
        return path.resolve().is_relative_to(resolve_workspace_root(WORKSPACE).resolve())
    except (OSError, RuntimeError):  # a link that loops leads to no file
        return False


def _stored(path: Path) -> str:
    """The path in the form an ending's instruction file is stored in."""
    from infra.config import WORKSPACE
    from tools.filesystem_gate import canonical_target_path

    return canonical_target_path(str(path), workspace=WORKSPACE)
