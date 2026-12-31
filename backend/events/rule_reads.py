"""The reads rule evaluation makes: the rules for an event, then threads and pause.

Each is one indexed read. The rules read is the one every event pays; the
others are made only after ``events.rules`` found a matching rule, so an event
no rule matches never pays them. The artifact's owner and lifecycle are
routing's, never read again here. A webhook pays its one read before routing's
ordered preparation (:func:`type_rules`), and none in it when no rule for its
type is enabled; only with a self-rule of its type is its connector's unrouted
scope read (:func:`unrouted_scopes`). Names no connector.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable, Mapping
from typing import Any

from infra.database import get_db
from infra.delegation_scope import PROJECT_SCOPE_PREFIX, WORKSPACE_SCOPE_ID
from infra.queries import thread_available_sql


def enabled_rules(
    db: sqlite3.Connection, connector: str, event_type: str,
    thread: str | None, scopes: list[str],
) -> list[sqlite3.Row]:
    """The enabled rules for one declared type in ``thread``'s scope, else in
    ``scopes``: one read through the
    ``(connector, event_type, enabled, scope, created_at)`` index."""
    if thread is not None:
        where = "scope=(SELECT CASE WHEN COALESCE(project_id,'')='' THEN ? ELSE ? || project_id END FROM threads WHERE id=?)"
        params = [WORKSPACE_SCOPE_ID, PROJECT_SCOPE_PREFIX, thread]
    elif scopes:
        where, params = f"scope IN ({','.join('?' * len(scopes))})", list(scopes)
    else:
        return []
    return db.execute(
        f"SELECT * FROM event_rules WHERE {where} AND connector=? AND event_type=? "
        "AND enabled=1 ORDER BY created_at, id",
        [*params, connector, event_type],
    ).fetchall()


_TYPE_RULES = "FROM event_rules WHERE connector=? AND event_type=? AND enabled=1"
_SELF_RULES = f"{_TYPE_RULES} AND action IN ('deliver','run_script') AND \"to\"='thread:' || created_by"


def _manifest(connector: str) -> Any:
    """The connector's manifest; ``None`` for a namespace an agent declared."""
    from events.connectors import get_manifest

    try:
        return get_manifest(connector)
    except KeyError:
        return None


def self_rules(db: sqlite3.Connection, connector: str, event_type: str) -> list[sqlite3.Row]:
    """Every enabled deliver or run_script rule to its own writer for one type, in any project."""
    return db.execute(f"SELECT * {_SELF_RULES} ORDER BY created_at, id",
                      (connector, event_type)).fetchall()


def type_rules(connector: str, event_type: str, read_facts: Iterable[str] = ()) -> tuple[bool, bool, bool]:
    """Whether any rule for one type is enabled, any self-rule, and any rule whose ``match``
    names a fact in ``read_facts``, in any project: one read, three probes. A rule is
    never evaluated here: a name is enough to know a connector must fetch that fact."""
    names = tuple(read_facts)
    db = get_db()
    try:
        row = db.execute(
            f"SELECT EXISTS(SELECT 1 {_TYPE_RULES}), EXISTS(SELECT 1 {_SELF_RULES}), "
            f"EXISTS(SELECT 1 {_TYPE_RULES} AND EXISTS (SELECT 1 FROM json_each(\"match\") "
            f"WHERE json_extract(value, '$.field') IN ({','.join('?' * len(names))})))",
            (connector, event_type) * 3 + names).fetchone()
    finally:
        db.close()
    return bool(row[0]), bool(row[1]), bool(row[2])


def unrouted_scopes(
    connector: str, event_type: str, facts: Mapping[str, Any], self_rule: bool | None = None,
) -> frozenset[str] | None:
    """The connector's unrouted scope for the event, should routing give it no thread.

    Only a writer's deliver rule to itself can fire there, so :func:`type_rules`
    first asks whether any exists for the type, unless the caller's ``self_rule``
    already says. With none, the connector's scope lookup (which may query policy
    and run a subprocess per registered source) never runs. ``None``: the
    lookup failed, which is not the same as an empty scope. A lookup may run a
    subprocess, so call it outside any write transaction and the preparation gate.
    """
    manifest = _manifest(connector)
    if manifest is None or manifest.unrouted_scope is None:
        return frozenset()
    if not (type_rules(connector, event_type)[1] if self_rule is None else self_rule):
        return frozenset()
    return manifest.unrouted_scope(facts)


def started_in(db: sqlite3.Connection, event: Any) -> str | None:
    """The scope the request a CORSIA-produced event answers was made in: that of the
    rule its manifest's declared fact names, which its writer was in when the request was
    queued. ``None`` when no fact is declared or the rule is gone. One primary-key read."""
    manifest = _manifest(event.connector)
    fact = manifest.request_rule_fact if manifest is not None else None
    if not fact:
        return None
    row = db.execute("SELECT scope FROM event_rules WHERE id=?", (event.facts.get(fact),)).fetchone()
    return row["scope"] if row else None


def threads(db: sqlite3.Connection, ids: Iterable[str | None]) -> dict[str, Mapping[str, Any]]:
    """Each named thread's project, parent and availability, in one read."""
    wanted = sorted({thread for thread in ids if thread})
    if not wanted:
        return {}
    rows = db.execute(
        f"SELECT id, project_id, spawned_by, agent_enabled, lifecycle_state, archived_reason, {thread_available_sql()} AS available "
        f"FROM threads WHERE id IN ({','.join('?' * len(wanted))})",
        wanted,
    ).fetchall()
    return {row["id"]: row for row in rows}


def paused(db: sqlite3.Connection, thread: str) -> bool:
    """R7: whether the thread's plan is paused (Plans owns the answer)."""
    from plans.public import thread_paused_since

    return thread_paused_since(db, thread) is not None


def explain_summary(event_id: Any, found: int) -> str:
    """The one-line answer to "why did this event go where it did", rule outcomes counted."""
    if found:
        return f"{found} rule outcome(s), newest first."
    if event_id:
        return ("No rule acted on an event with this id. If you emitted it, pass the event_id "
                "from emit's receipt.")
    return "No rule acted on events for this file."
