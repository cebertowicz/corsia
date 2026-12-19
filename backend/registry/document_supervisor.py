"""Who owns a registered document, who supervises it, and who may be picked.

The one place that decides these: the document header shows them, comment
delivery (new comments and re-opens alike) asks ``comment_recipients``, and the
ownership PUT asks ``ownership``'s choices before
changing either. Who owns it follows the registry owner alone, the same reading
``may_edit_document`` makes: a ``ui`` owner is the person's, so agents suggest;
a ``project:`` owner is represented by that project's conductor.

A supervisor pick is checked once, when the person makes it: it must be one of
``ownership``'s choices. Every reader then takes the stored pick as it is while
its agent is available, so what is stored, shown and routed is one value.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from pathlib import Path
from typing import Any

from infra.auth import is_owner_sentinel
from infra.queries import thread_is_available
from registry.identity_metadata import parse_metadata
from registry.shared_principals import (
    UI_PRINCIPAL,
    artifact_owner,
    document_project,
    person_owner_label,
    pickable_agents,
    scope_conductor,
)

log = logging.getLogger(__name__)

SUPERVISOR_KEY = "supervisor_thread_id"

# Supervisor picks are stored in artifact identity metadata.
def _thread(db, thread_id: str | None):
    if not thread_id:
        return None
    return db.execute(
        "SELECT id,title,project_id,user_id,agent_enabled,lifecycle_state,archived_reason FROM threads WHERE id=?",
        (thread_id,),
    ).fetchone()


def _paused_threads(db, thread_ids: list[str]) -> set[str]:
    """The threads among ``thread_ids`` with a paused plan, in one query."""
    if not thread_ids:
        return set()
    marks = ",".join("?" * len(thread_ids))
    return {
        str(row[0]) for row in db.execute(
            f"SELECT DISTINCT owner_id FROM plans WHERE owner_kind='thread' AND state='paused' AND owner_id IN ({marks})",
            thread_ids,
        ).fetchall()
    }


def _status(row, paused: set[str]) -> str:
    """``ready``, ``paused`` or ``gone`` (archived, purged or missing)."""
    if row is None or not thread_is_available(row):
        return "gone"
    return "paused" if str(row["id"]) in paused else "ready"


def owner_kind(owner: str | None) -> str:
    """Classify the stored owner without treating a project as a person."""
    if owner == UI_PRINCIPAL:
        return "person"
    if not owner or is_owner_sentinel(owner):
        return "none"
    return "agent"


def _scope(db, artifact: dict[str, Any], workspace: Path) -> tuple[str | None, str | None] | None:
    """The ``(project id, conductor)`` of the scope that holds the document, or ``None`` when it can't be resolved."""
    path = artifact.get("path") or artifact.get("external_id")
    if not path:
        return None
    try:
        project_id = document_project(path, workspace=workspace, db=db)[1]
        return project_id, scope_conductor(project_id, db=db)
    except (ValueError, OSError):
        log.warning("Couldn't resolve the scope of document %s", artifact.get("id"), exc_info=True)
        return None


def stored_pick(artifact: dict[str, Any]) -> str | None:
    """The supervisor the person picked, as stored; every reader and the ownership PUT read this one value."""
    return parse_metadata(artifact.get("metadata")).get(SUPERVISOR_KEY) or None


def _supervisor(
    db, owner: str | None, pick: str | None, conductor: Callable[[], str | None],
) -> tuple[Any, str]:
    """The effective supervisor's thread row and where it came from, or ``(None, "none")``.

    The first available of: the agent the person picked, the owning agent, the
    scope conductor (looked up only when reached). The header shows it and
    comments go to it, so the two cannot disagree.
    """
    candidates: list[tuple[Callable[[], str | None], str]] = [
        (lambda: pick, "picked"),
        (lambda: owner if owner_kind(owner) == "agent" else None, "owner"),
        (conductor, "conductor"),
    ]
    for candidate, source in candidates:
        row = _thread(db, candidate())
        if row is not None and thread_is_available(row):
            return row, source
    return None, "none"


def effective_supervisor(db, artifact: dict[str, Any], *, owner: str | None, workspace: Path):
    """Resolve the same effective supervisor for the header and other consumers."""
    return _supervisor(
        db, owner, stored_pick(artifact), lambda: (_scope(db, artifact, workspace) or (None, None))[1],
    )


def comment_recipients(db, artifact: dict[str, Any], *, workspace: Path) -> tuple[str, ...]:
    """Who every comment on a document goes to, and exactly who a re-open goes to.

    The supervisor the header shows and the owner it shows, whatever its kind:
    the owning agent, or the person (``ui``) on a document they own. A released
    document with neither still reaches the agent that last owned it.
    """
    owner = artifact_owner(str(artifact["id"]), db=db)
    row, _source = effective_supervisor(db, artifact, owner=owner, workspace=workspace)
    recipient_owner = (scope_conductor(owner.removeprefix("project:"), db=db) or UI_PRINCIPAL
                       if owner and owner.startswith("project:") else owner)
    found = tuple(dict.fromkeys(str(who) for who in (row["id"] if row is not None else None, recipient_owner) if who))
    released_owner = artifact.get("parent_thread_id")
    return found or ((str(released_owner),) if owner is None and owner_kind(released_owner) == "agent" else ())


def is_multi_person(db) -> bool:
    """More than one person account uses this CORSIA."""
    return person_accounts(db) > 1


SHARED_ACCESS_NOTE = "Giving it to an agent hides it from {names}."
SHARED_ACCESS_REFUSAL_SUFFIX = " Choose Give it anyway to go ahead."


def other_accounts(db, user_id: str) -> list[str]:
    """List every other account in case-insensitive order."""
    return sorted((str(row[0]) for row in db.execute("SELECT id FROM users WHERE id != ?", (user_id,)).fetchall()), key=str.casefold)


def shared_access_note(accounts: list[str]) -> str | None:
    """Name the accounts that would lose access in the shared warning."""
    if not accounts:
        return None
    if len(accounts) == 1:
        names = accounts[0]
    elif len(accounts) == 2:
        names = f"{accounts[0]} and {accounts[1]}"
    elif len(accounts) == 3:
        names = f"{accounts[0]}, {accounts[1]} and {accounts[2]}"
    else:
        names = f"{accounts[0]}, {accounts[1]} and {len(accounts) - 2} others"
    return SHARED_ACCESS_NOTE.format(names=names)
# Who may own an instruction or standards file: registry.instruction_owners.check_owner_change picks one.
# The owner picker shows the person this one; the others answer an agent's tool call or the rehome API.
PERSON_OWNER_REFUSAL = (
    "Couldn’t change the owner. Agents follow this document as instructions, so pick yourself or {agents}."
)
PERSON_ONLY_OWNER_REFUSAL = (
    "Couldn’t change the owner. Agents follow this document as instructions, so only you can own it."
)
INSTRUCTION_FILE_REFUSAL = (
    "`{path}` is an instruction file every agent in {scope} loads, so only the person or {lead} (this scope's "
    "lead) may own it. Ownership was not changed. Hand it to one of them instead; to change what it says, "
    "suggest the edit with `doc_comment_create`."
)
STANDARDS_FILE_REFUSAL = (
    "`{path}` holds the standards for the {workflow_ref} workflow, so only the person or {workflow_owner} "
    "(that workflow's owner) may own it. Ownership was not changed. Hand it to one of them instead; to change "
    "what it says, suggest the edit with `doc_comment_create`."
)
UNCHOSEN_OWNER_REFUSAL = (
    "`{path}` is an instruction file agents load, so it needs an owner the person or {who} chose. "
    "{what} was refused. Ask {who} to take it on, or put the file outside `context/` and `shared/standards/`."
)
# The same two sentences when no agent may own the file (its scope has no lead agent).
INSTRUCTION_FILE_NO_LEAD_REFUSAL = (
    "`{path}` is an instruction file every agent in {scope} loads, and {scope} has no lead agent, so only the "
    "person may choose its owner. Ownership was not changed. To change what it says, suggest the edit with "
    "`doc_comment_create`."
)
UNCHOSEN_OWNER_NO_LEAD_REFUSAL = (
    "`{path}` is an instruction file agents load, so it needs an owner the person chose. "
    "{what} was refused. Ask the person to take it on, or put the file outside `context/` and `shared/standards/`."
)
AGENT_FILE_REFUSAL = (
    "`{path}` is {agent}'s own instructions, so only {agent} or the person may own it. Ownership was not changed."
)


def hides_shared_access(current: str | None, new_owner: str | None, accounts: list[str]) -> bool:
    """Whether this change hides a shared document from other accounts."""
    return bool(accounts and current and is_owner_sentinel(current) and new_owner and not is_owner_sentinel(new_owner))


def ownership(
    db, artifact: dict[str, Any], *, user_id: str, workspace: Path, multi_person: bool,
    owner_agents: tuple[str, ...] | None,
) -> dict[str, Any]:
    """Return the owner, effective supervisor and scoped picker choices for a document.

    ``owner_agents`` is the document's allowed agents (``registry.instruction_owners.owner_agents_at``), read by
    the caller before any write transaction: the agents the Owner picker offers, or None for all.
    """
    owner = artifact_owner(str(artifact["id"]), db=db)
    accounts = other_accounts(db, user_id)
    display_owner = (scope_conductor(owner.removeprefix("project:"), db=db)
                     if owner and owner.startswith("project:") else owner)
    kind = owner_kind(display_owner)
    owner_user_id = parse_metadata(artifact.get("metadata")).get("owner_user_id")
    scope = _scope(db, artifact, workspace)
    owner_row = _thread(db, display_owner) if kind == "agent" else None
    row, source = effective_supervisor(db, artifact, owner=owner, workspace=workspace)
    agents = [] if scope is None else pickable_agents(scope[0], user_id, db=db)
    paused = _paused_threads(db, [str(agent["id"]) for agent in agents] + ([str(row["id"])] if row is not None else []))
    status = _status(row, paused)
    supervisor = None if row is None else {
        "id": str(row["id"]), "name": str(row["title"] or row["id"]), "source": source, "status": status,
    }
    choices = [
        {"id": str(agent["id"]), "name": str(agent["title"] or agent["id"]), "status": _status(agent, paused),
         "responsibility": str(agent["agent_responsibility"] or "").strip()}
        for agent in agents
    ]
    return {
        "owner": {"kind": kind, "id": display_owner if kind == "agent" else None,
                  "name": str(owner_row["title"] or display_owner) if owner_row is not None else None,
                  "label": person_owner_label(owner, db=db, user_id=user_id,
                                              owner_user_id=owner_user_id),
                  "recorded_viewer": owner == "ui" and bool(owner_user_id) and owner_user_id == user_id},
        "supervisor": supervisor,
        "can_act": status == "ready",
        "multi_person": multi_person,
        "shared_access_note": shared_access_note(accounts) if hides_shared_access(owner, "agent", accounts) else None,
        "other_accounts": accounts,
        # None when the scope couldn't be resolved, so the picker says it couldn't load rather than "no agents".
        "scope": None if scope is None else "project" if scope[0] is not None else "workspace",
        "choices": choices,
        # The choices the Owner picker offers beside the person; None when it offers every choice.
        "owner_choices": None if owner_agents is None else [
            choice["id"] for choice in choices if choice["id"] in owner_agents],
    }


def person_accounts(db) -> int:
    return int(db.execute("SELECT COUNT(*) FROM users").fetchone()[0])
