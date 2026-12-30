"""The file that a workflow or lesson ending opens, for the rows of one page.

An ending names a workflow by the version that carries the correction, and a lesson by its id. A workflow's
version is the commit that last changed its file, so the history says which file that is, whatever has its
name today; a System version holds its path. A lesson is in the file that holds its id. Each is matched to
one file its agent has now, or to none: a commit the history doesn't hold, one that changed two skills, an id
in two files, and a file outside the workspace all open nothing. Finding a file writes none.
"""

from __future__ import annotations

import re
import sqlite3
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from loguru import logger

from core.lesson_files import CAPTURE_DIR
from core.lesson_report_inventory import source_record
from core.skill_scanning import WantedSkills, skill_files
from core.skill_sidecar import SIDECAR_FILE
from core.system_projection import projected_skill_file
from infra.guidance_history_paths import SYSTEM_VERSION_PREFIX, committed_files, read_inside

# What each ending names its file by.
_NAMED_BY = {"workflow": "workflow_version", "lesson": "lesson_id"}
_SKILL_FILE = "SKILL.md"
_SYSTEM_VERSION = re.compile(rf"{SYSTEM_VERSION_PREFIX}skills/([A-Za-z0-9][A-Za-z0-9_.-]*)/SKILL\.md:.+")
_COMMIT = re.compile(r"[0-9a-f]{40}(?:[0-9a-f]{24})?")

Ended = tuple[str, str, str]


@dataclass(frozen=True)
class _Held:
    """What one of an agent's folders holds now: each file where it really is, and those with each lesson."""

    files: set[Path]
    lessons: dict[str, set[Path]]


def ended_in(agent_id: str, ending: dict[str, Any]) -> Ended | None:
    """The agent, the kind of ending and what it names, when that can lead to a file."""
    outcome = str(ending.get("outcome"))
    named = ending.get(_NAMED_BY[outcome]) if outcome in _NAMED_BY else None
    return (agent_id, outcome, named) if named else None


def ending_files(db: sqlite3.Connection, ended: Iterable[Ended]) -> dict[Ended, str]:
    """The stored path of each ending's one file; an ending with none is left out."""
    from core.skill_resolution import scope_roots
    from core.workspace_layout import resolve_workspace_root
    from infra.config import WORKSPACE

    asked: dict[str, set[tuple[str, str]]] = defaultdict(set)
    named: dict[str, set[str]] = {outcome: set() for outcome in _NAMED_BY}
    for agent, outcome, name in ended:
        asked[agent].add((outcome, name))
        named[outcome].add(name)
    workspace = resolve_workspace_root(WORKSPACE)
    changed = _changed_by(workspace, named["workflow"])
    # Answered here as not available, so no scan asks for the System root: asking can rewrite its files.
    wanted = WantedSkills(system={WORKSPACE: None})
    held: dict[Path, _Held] = {}
    found: dict[Ended, str] = {}
    for agent, endings in asked.items():
        project = db.execute("SELECT project_id FROM threads WHERE id=?", (agent,)).fetchone()["project_id"]
        roots, _reason = scope_roots(thread_id=agent, project_id=project, workspace=WORKSPACE, db=db, wanted=wanted)
        for root, _scope, _id in roots:
            if root not in held:
                held[root] = _held_in(root, workspace, named["lesson"])
        has = [held[root] for root, _scope, _id in roots]
        for outcome, name in endings:
            if outcome == "lesson":
                files = set().union(*(folder.lessons.get(name, set()) for folder in has))
            elif system := _SYSTEM_VERSION.fullmatch(name):
                files = _system_file(workspace, system[1])
            else:
                files = {changed[name]} if any(changed.get(name) in folder.files for folder in has) else set()
            if len(files) == 1:
                found[agent, outcome, name] = files.pop().relative_to(workspace).as_posix()
    return found


def _system_file(workspace: Path, name: str) -> set[Path]:
    on_disk = projected_skill_file(workspace, name)
    file = None if on_disk is None else _real(on_disk, workspace)
    return set() if file is None else {file}


def _changed_by(workspace: Path, versions: set[str]) -> dict[str, Path]:
    """The one skill file that each version's commit changed. With two, whichever is still here may be the other one.

    A version is the commit of its ``SKILL.md``, then of its ``corsia.yaml`` when it has one: both have to fit.
    """
    from infra.guidance_git import GitFault

    split = {version: version.split("+") for version in versions}
    commits = {version: parts for version, parts in split.items() if all(map(_COMMIT.fullmatch, parts))}
    try:
        files = committed_files(workspace, set().union(*commits.values()), (_SKILL_FILE, SIDECAR_FILE))
    except GitFault as exc:
        logger.warning("the corrections list links no workflow file: {}", exc)
        return {}
    changed = {
        version: [
            workspace / path for path in files.get(skill, ())
            if path.endswith(f"/{_SKILL_FILE}")
            and all(path.removesuffix(_SKILL_FILE) + SIDECAR_FILE in files.get(commit, ()) for commit in sidecar)
        ]
        for version, (skill, *sidecar) in commits.items()
    }
    return {version: paths[0] for version, paths in changed.items() if len(paths) == 1}


def _held_in(root: Path, workspace: Path, lessons: set[str]) -> _Held:
    """One folder's skills and captures. A capture that became a trial no longer holds its lesson."""
    held = _Held(set(), defaultdict(set))
    for path in (*skill_files(root), *root.joinpath(*CAPTURE_DIR).glob("*.md")):
        file = _real(path, workspace)
        if file is None:
            continue
        held.files.add(file)
        if not lessons:
            continue
        try:
            text = (read_inside(workspace, file.relative_to(workspace).as_posix()) or b"").decode()
        except (OSError, ValueError):  # one that isn't text, or that a link now leads to, is not the file
            continue
        if not any(lesson in text for lesson in lessons):  # parsing every skill would cost far more than reading it
            continue
        record = source_record(text, str(file))
        if record is not None and record["id"] in lessons and record["state"] != "superseded":
            held.lessons[record["id"]].add(file)
    return held


def _real(path: Path, workspace: Path) -> Path | None:
    """Where the file really is, or None outside the workspace.

    The answer is what gets read and sent, never the path asked about, so a link changed since isn't followed.
    """
    try:
        file = path.resolve()
    except (OSError, RuntimeError):  # a link that loops leads to no file
        return None
    return file if file.is_relative_to(workspace) else None
