"""Schema 225 -> 226: rebuild the plan revision trigger from a frozen copy (#4147).

``bump_plan_revision_node_update`` fires on an update of the ``plan_nodes`` columns it
names. Step 105 -> 106 writes it from the live ``infra.plan_aggregates_schema`` constant,
so what that step wrote depended on when it ran: a database that passed 106 before
``intent`` and ``intent_node_id`` joined the list (#1255) keeps a trigger that ignores
them, and one that passed before ``later`` joined (#2369) ignores ``later``. A fresh
install and a database that passes 106 today watch all three. No later step rebuilt it.

This step drops the trigger and creates it again from the copy below, which is the text
the fresh schema declares at 226, so every database ends with the same definition. It
reads and writes no row, and a trigger statement fires no trigger, so no plan's
``revision`` or ``updated_at`` moves. A database without both plan tables is skipped.

The copy is deliberately frozen rather than imported: a step keeps writing the text it
was written with. The migration test pins it equal to the live constant, so a change to
the live definition fails there until a new step carries the new text.

Runs inside the runner's transaction; it never commits or rolls back.
"""

from __future__ import annotations

import sqlite3

#: The plan_nodes columns the trigger watches at schema 226.
_NODE_COLUMNS_226: tuple[str, ...] = (
    "id", "plan_id", "parent_id", "order_key", "kind", "title", "description",
    "intent", "intent_node_id", "workflow_ref", "workflow_version", "workflow_step", "difficulty", "size",
    "acceptance_criteria", "checkpoint_exception", "state", "assignee",
    "spawn_kind", "owner_thread_id", "executor_thread_id", "spawned_thread_id",
    "follow_up_of", "requirements_revision", "commitment_id",
    "watchdog_budget_seconds", "revision", "created_at", "updated_at", "archived_at", "later",
)

#: The plan revision trigger as schema 226 declares it, byte for byte: SQLite stores the
#: statement's text, so an upgraded database matches a fresh one only if the text does.
NODE_UPDATE_TRIGGER_226_SQL = f"""
    CREATE TRIGGER IF NOT EXISTS bump_plan_revision_node_update
    AFTER UPDATE OF {", ".join(_NODE_COLUMNS_226)} ON plan_nodes
    BEGIN
        UPDATE plans SET revision=revision+1, updated_at=NEW.updated_at
        WHERE id=NEW.plan_id;
    END;
"""


def migrate_225_to_226(conn: sqlite3.Connection) -> None:
    tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if {"plans", "plan_nodes"} <= tables:
        conn.execute("DROP TRIGGER IF EXISTS bump_plan_revision_node_update")
        conn.execute(NODE_UPDATE_TRIGGER_226_SQL)
