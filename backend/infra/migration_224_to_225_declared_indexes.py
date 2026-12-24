"""Schema 224 -> 225: create the four indexes only ``SCHEMA_SQL`` declares, on an upgraded database.

``infra.schema.SCHEMA_SQL`` runs only on a database with no tables; an existing database gets
migrations only, and no migration creates ``idx_messages_session``, ``idx_messages_turn_calls``,
``idx_threads_user`` or ``idx_active_turns_session``. A database that lacks one has no path to it,
and every read that forces it with ``INDEXED BY`` (the Measurement tool-results and plan-activity
reads, the machinery-cost job, the owed-verdict read, turn summaries) refuses with
``no such index``. An upgraded install was seen without ``idx_threads_user``; why it lacked it is
not established. The frozen canonical dev schema 78 already carries all four.

The other two ``SCHEMA_SQL`` active-turn partial indexes, ``idx_active_turns_idle_checkpoint_due``
and ``idx_active_turns_pending_usage``, are created by steps 9 -> 10 and 13 -> 14, so every
upgraded database has them and they are not repeated here.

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
)


def migrate_224_to_225(conn: sqlite3.Connection) -> None:
    for table, columns, statement in _DECLARED_INDEXES:
        present = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
        if columns <= present:
            conn.execute(statement)
