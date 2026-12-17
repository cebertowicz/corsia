"""Schema 224 -> 225: give a database upgraded from an older one the indexes only ``SCHEMA_SQL`` declared.

``infra.schema.SCHEMA_SQL`` runs only on a database with no tables; an existing database gets
migrations only, and none of them named these six indexes. A database created before one was
declared therefore never had it, and every read that forces it with ``INDEXED BY`` (the
Measurement tool-results and plan-activity reads, the machinery-cost job, the owed-verdict read,
turn summaries, idle checkpoints, the usage remainder) refused with ``no such index``.

Each statement is the one ``infra.schema`` declares, text for text; the migration test compares
the stored definitions with a fresh database's. A statement runs only where its table has every
column it names, so a partial database is skipped. Where the index already exists
``IF NOT EXISTS`` does nothing.

Runs inside the runner's transaction; it never commits or rolls back.
"""

from __future__ import annotations

import sqlite3

#: (table, columns the index names, statement), in the order ``infra.schema`` declares them.
_DECLARED_INDEXES = (
    (
        "messages",
        {"thread_id", "created_at"},
        "CREATE INDEX IF NOT EXISTS idx_messages_session ON messages(thread_id, created_at)",
    ),
    (
        "messages",
        {"thread_id", "role", "metadata"},
        """CREATE INDEX IF NOT EXISTS idx_messages_turn_calls
        ON messages(
            thread_id,
            role,
            json_extract(metadata, '$.turn_id')
        ) WHERE role='assistant' AND json_valid(metadata)""",
    ),
    (
        "threads",
        {"user_id", "updated_at"},
        "CREATE INDEX IF NOT EXISTS idx_threads_user ON threads(user_id, updated_at DESC)",
    ),
    (
        "active_turns",
        {"thread_id"},
        "CREATE INDEX IF NOT EXISTS idx_active_turns_session ON active_turns(thread_id)",
    ),
    (
        "active_turns",
        {"ended_at", "turn_order", "idle_checkpoint_pending"},
        """CREATE INDEX IF NOT EXISTS idx_active_turns_idle_checkpoint_due
        ON active_turns(ended_at,turn_order) WHERE idle_checkpoint_pending=1""",
    ),
    (
        "active_turns",
        {"turn_order", "usage_receipts_json"},
        """CREATE INDEX IF NOT EXISTS idx_active_turns_pending_usage
        ON active_turns(turn_order) WHERE usage_receipts_json <> '{}'""",
    ),
)


def migrate_224_to_225(conn: sqlite3.Connection) -> None:
    for table, columns, statement in _DECLARED_INDEXES:
        present = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
        if columns <= present:
            conn.execute(statement)
