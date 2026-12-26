"""Who the Workflows table and an opened workflow name as a workflow's owner.

A workflow that declares measures has the owner its verdicts go to (``WorkflowHistory.owner``), and that
one is shown. Any other is named here, for reading only: the agent its skill belongs to under
``tools.workflow_owners``, or, where that rule names none, the recorded owner of its SKILL.md. The skill
is the one the agent of the workflow's latest run resolves, so a name two projects both use shows the
one last run. The person is "the user", because agents read this too; the screen says "You". Nothing
here is written back to the history, because its owner is also who a verdict wakes.
"""
from __future__ import annotations

import sqlite3
from collections import defaultdict
from typing import Any, Iterable

from api.measurement_workflow_threads import agents, labels
from registry.instruction_owners import recorded_owner
from registry.shared_principals import UI_PRINCIPAL, scope_conductor
from tools.workflow_owners import thread_workflow_owners

_PROJECT = "project:"


def shown_owners(db: sqlite3.Connection,
                 workflows: Iterable[tuple[str, str | None, str]]) -> dict[str, dict[str, Any] | None]:
    """Each workflow's owner as ``{"id", "label"}``, or None when no one is recorded.

    ``workflows`` gives each one's reference, the owner its verdicts go to (or None) and its latest run's id.
    """
    asked = list(workflows)
    owners = {ref: owner for ref, owner, _run in asked}
    runs = {ref: run for ref, owner, run in asked if owner is None}
    runners = agents(db, runs.values()) if runs else {}
    by_runner: dict[str, set[str]] = defaultdict(set)
    for ref, run in runs.items():
        if runner := runners[run]:
            by_runner[runner["id"]].add(ref)
    for runner_id, refs in by_runner.items():
        for ref, entry in thread_workflow_owners(runner_id, db, frozenset(refs)).items():
            owners[ref] = entry.owner or _file_owner(entry.skill.path, db)
    names = labels(db, {owner for owner in owners.values() if owner and owner != UI_PRINCIPAL})
    return {ref: None if owner is None else {"id": owner, "label": "the user" if owner == UI_PRINCIPAL else names.get(owner)}
            for ref, owner in owners.items()}


def _file_owner(path: Any, db: sqlite3.Connection) -> str | None:
    """The file's recorded owner; a file its project holds is its conductor's."""
    owner = recorded_owner(path, db=db)
    if owner is None or not owner.startswith(_PROJECT):
        return owner
    return scope_conductor(owner.removeprefix(_PROJECT), db=db)
