"""Schema 224 -> 225: give a database upgraded from an older one the ``threads`` per-user index.

``idx_threads_user`` is declared only in ``infra.schema.SCHEMA_SQL``, which runs on a database
with no tables; an existing database gets migrations only, and none of them named this index.
A database created before the index was declared therefore never had it, and every read that
names it with ``INDEXED BY`` (the Measurement tool-results, plan-activity and owed-verdict
reads) refused with ``no such index``. The statement matches ``infra.schema`` exactly.

Runs inside the runner's transaction; it never commits or rolls back.
"""

from __future__ import annotations

import sqlite3


def migrate_224_to_225(conn: sqlite3.Connection) -> None:
    columns = {row[1] for row in conn.execute("PRAGMA table_info(threads)")}
    if {"user_id", "updated_at"} <= columns:
        conn.execute("CREATE INDEX IF NOT EXISTS idx_threads_user ON threads(user_id, updated_at DESC)")
