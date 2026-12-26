"""Who the Workflows table and an opened workflow name as a workflow's owner.

A workflow that declares measures has the owner its verdicts go to (``WorkflowHistory.owner``), and that
one is shown. Any other is named here, for reading only: the agent its skill belongs to under
``tools.workflow_owners``, or, where that rule names none, the recorded owner of its SKILL.md. The skill
is the one the agent of the workflow's latest run resolves, so a name two projects both use shows the
one last run. Nothing here is written back to the history, because its owner is also who a verdict wakes.
"""
from __future__ import annotations

import sqlite3
from collections import defaultdict
from pathlib import Path
from typing import Any, Iterable

from api.measurement_workflow_threads import agents, labels
from core.skill_scanning import WantedSkills
from registry import service
from registry.identity_metadata import parse_metadata
from registry.shared_principals import UI_PRINCIPAL, artifact_owner, person_owner_label, scope_conductor
from tools.workflow_owners import thread_workflow_owners

_PROJECT = "project:"


def shown_owners(db: sqlite3.Connection, user_id: str,
                 workflows: Iterable[tuple[str, str | None, str]]) -> dict[str, dict[str, Any] | None]:
    """Each workflow's owner as ``{"id", "label"}``, or None when no one is recorded.

    ``workflows`` gives each one's reference, the owner its verdicts go to (or None) and its latest run's
    id. An owner with no agent behind it any more, or a mistyped one, is labelled by the id recorded.
    """
    asked = list(workflows)
    owners = {ref: owner for ref, owner, _run in asked}
    people: dict[str, dict[str, Any]] = {}
    runs = {ref: run for ref, owner, run in asked if owner is None}
    runners = agents(db, runs.values()) if runs else {}
    by_runner: dict[str, set[str]] = defaultdict(set)
    for ref, run in runs.items():
        if runner := runners[run]:
            by_runner[runner["id"]].add(ref)
    declared: dict[Path, list[tuple[Path, str | None]]] = {}
    for runner_id, refs in by_runner.items():
        for ref, entry in thread_workflow_owners(runner_id, db, WantedSkills(frozenset(refs), declared)).items():
            owners[ref], account = (entry.owner, None) if entry.owner else _file_owner(entry.skill.path, db)
            if owners[ref] == UI_PRINCIPAL:
                people[ref] = _person(account, user_id, db)
    names = labels(db, {owner for ref, owner in owners.items() if owner and ref not in people})
    return {ref: people.get(ref) or (None if owner is None else {"id": owner, "label": names.get(owner) or owner})
            for ref, owner in owners.items()}


def _person(account: str | None, user_id: str, db: sqlite3.Connection) -> dict[str, Any]:
    """A person as an owner: ``viewer`` when it is the one asking, whom the screen calls "You".

    Agents read the same answer, where "You" would be the agent, so the label says "the user".
    """
    label = person_owner_label(UI_PRINCIPAL, db=db, user_id=user_id, owner_user_id=account)
    viewer = label == "You"
    return {"id": UI_PRINCIPAL, "label": "the user" if viewer else label, "viewer": viewer}


def _file_owner(path: Path, db: sqlite3.Connection) -> tuple[str | None, str | None]:
    """The file's recorded owner, and the account of a person who is it; a project's file is its conductor's."""
    identity = service.find_file_identity(str(path), db=db)
    owner = artifact_owner(str(identity["id"]), db=db) if identity else None
    if identity is None or owner is None:
        return None, None
    if owner.startswith(_PROJECT):
        return scope_conductor(owner.removeprefix(_PROJECT), db=db), None
    return owner, parse_metadata(identity["metadata"]).get("owner_user_id")
