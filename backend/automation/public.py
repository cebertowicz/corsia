"""Public entry points for starting automation work in a caller's transaction."""

from __future__ import annotations

import sqlite3
import uuid
from datetime import datetime, timezone

from infra.conductor import WORKSPACE_SCOPE as CONDUCTOR_WORKSPACE_SCOPE, get_scope_coordinator
from infra.database import TransactionOwnershipError
from infra.delegation_scope import scope_label
from infra.write_effects import after_commit_merged

# Automation's own token for "no project": what ``automation_schedules.scope_id`` stores.
WORKSPACE_SCOPE = "__workspace__"


def coordinator_scope(scope: str | None) -> str:
    """The scope name the conductor surface resolves for the scope ``scope`` selects.

    Automation stores the workspace as ``WORKSPACE_SCOPE``; ``infra.conductor`` knows that
    scope only as its own ``WORKSPACE_SCOPE`` and would look for a project literally named
    ``__workspace__``. Ask the conductor with this name; keep the stored token for
    ``scope_id`` comparisons. A project id means the same thing to both and passes through.
    This is the one place the two vocabularies meet.
    """
    return CONDUCTOR_WORKSPACE_SCOPE if not scope or scope == WORKSPACE_SCOPE else str(scope)


def rule_scope(scope: str | None) -> str:
    """The event rule scope a schedule's ``scope_id`` stands for.

    A rule stores ``project:<id>`` or ``workspace`` (``infra.delegation_scope.scope_label``); a
    schedule stores the bare project id or ``WORKSPACE_SCOPE``. A rule and the script it runs
    are compared through this, when the rule is written and when its run would start, never
    by their two stored values.
    """
    return scope_label(None if not scope or scope == WORKSPACE_SCOPE else str(scope))


class StepScriptUnavailable(Exception):
    """A requested settle script is unavailable."""

    def __init__(self, cause: str) -> None:
        super().__init__(cause)
        self.cause = cause


def registered_scripts(connection: sqlite3.Connection) -> list[tuple[str, str | None]]:
    """Each script still registered to run: its file, and the instant it was paused, or None while active.

    What starts it doesn't matter: a clock, an event rule or a plan step. ``updated_at`` is the
    instant of the pause, because nothing moves it while a script stays paused: the run that
    pauses a script settles at that same instant, and any later write approves or cancels it.
    """
    return [(row[0], row[1]) for row in connection.execute(
        "SELECT script_path, CASE state WHEN 'paused' THEN updated_at END FROM automation_schedules "
        "WHERE kind = 'script' AND state IN ('active', 'paused') AND script_path != '' ORDER BY id")]


def _wake_sweep(_items: list) -> None:
    from infra.sweep_wake import sweep_soon

    sweep_soon()


def settle_script_row(
    connection: sqlite3.Connection, *, settle_name: str, project_id: str | None,
):
    """The scope's active schedule for one settle script, or None when nothing will run it.

    The scope's coordinator owns the queue, so a name no coordinator registered
    has no row: ``start_step_script`` refuses, and a harvest that finds one tells
    its author instead of waiting.
    """
    scope = project_id or WORKSPACE_SCOPE
    coordinator = get_scope_coordinator(coordinator_scope(scope), db=connection)
    return connection.execute(
        "SELECT id, thread_id FROM automation_schedules WHERE kind = 'script' "
        "AND state = 'active' AND scope_id = ? AND json_extract(payload_json, '$.settle_name') = ? "
        "AND thread_id = ?", (scope, settle_name, coordinator),
    ).fetchone()


def start_step_script(
    connection: sqlite3.Connection, *, settle_name: str, project_id: str | None,
    node_id: str, attempt_id: str, stdin: bytes,
) -> str:
    """Queue a named script in the caller's write and wake the sweep afterward."""
    if not connection.in_transaction:
        raise TransactionOwnershipError("start_step_script requires a write transaction")
    scope = project_id or WORKSPACE_SCOPE
    row = settle_script_row(connection, settle_name=settle_name, project_id=project_id)
    if row is None:
        raise StepScriptUnavailable(f"settle_script_missing:{settle_name}")
    run_id = uuid.uuid4().hex
    connection.execute(
        "INSERT INTO step_script_runs "
        "(run_id, script_id, thread_id, scope_id, node_id, attempt_id, stdin, state, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, 'queued', ?)",
        (run_id, row["id"], row["thread_id"], scope, node_id, attempt_id, stdin,
         datetime.now(timezone.utc).isoformat()),
    )
    after_commit_merged(connection, "step_script_sweep", [run_id], _wake_sweep)
    return run_id
